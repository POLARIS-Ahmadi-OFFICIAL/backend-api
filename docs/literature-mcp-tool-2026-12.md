# Literature evidence as an MCP tool, December 2026

This is the record of the first step of the POLARIS tools-and-skills migration. It covers what was built, why, the decisions behind it, how it was tested, and what is still open. For how to use the tool day to day, see [literature-agent.md → MCP tool and skill](./literature-agent.md#mcp-tool-and-skill).

- **Branch:** built on `feat/literature-mcp-tool`, merged into `fix/literature-agent-workflow` on 2026-12-21 (`15bf725..0b5099a`), then into `main` the same day (`4e46142`).
- **Design spec:** [`docs/superpowers/specs/2026-12-21-literature-mcp-tool-design.md`](./superpowers/specs/2026-12-21-literature-mcp-tool-design.md)
- **Implementation plan:** [`docs/superpowers/plans/2026-12-21-literature-mcp-tool.md`](./superpowers/plans/2026-12-21-literature-mcp-tool.md)
- **Source requirements:** the team document *POLARIS MCP Tools and Skills*, section "The first implementation exercise".

## Why

The goal was **reuse and readability**, not answer quality or speed:

- **Reuse.** Before this work, the evidence service could only be reached through POLARIS's own routes: the REST endpoints, `AgentTask` actions in `polaris_orchestrator.py`, and the hypothesis flow. Another agent could not discover it or know what it returns. Now it is a standard MCP tool that the Hypothesis agent and outside agent apps (Claude Desktop, Claude Code, CrewAI) can call.
- **Readability.** The service was one 1,389-line file holding job management, search ranking, ontology query plans and packet assembly. The packet was an untyped dict, and the MCP-related files had misleading names and locations. Other teams could not easily follow it.

Behavior was meant to stay the same. The Hypothesis agent gets the same evidence it got before.

## What was built

### One POLARIS MCP server with one tool

`literature_get_evidence(query, profile_id="hypothesis_support", limit=None)` returns a typed `EvidencePacket`. It is read-only: no tool starts extraction or retrieval jobs.

```text
Hypothesis agent ──(in-memory MCP session)──┐
                                            ├──▶  polaris FastMCP server  ──▶  LiteratureAgentService
Outside agent apps ──(HTTP /mcp/, bearer)───┘     literature_get_evidence
```

- **Internal callers** (the Hypothesis agent, in memory) get the controller path, `write_evidence_packet`, exactly as before.
- **External callers** (HTTP) get the in-process search, `evidence_packet`. It reads the same corpus but never starts a subprocess or writes files, and a warning in the packet says so.
- The **server** decides which path to use from the transport. A caller cannot choose it through tool arguments.

### A typed evidence packet with a coverage status

`app/literature/schemas.py` defines `EvidencePacket`, `EvidencePaper`, `EvidenceClaim` and `EvidenceCoverage`. The REST endpoint, the MCP tool and the Hypothesis agent share it. Every answer carries `coverage.status`:

| Status | When |
|---|---|
| `strong` | At least one strongly relevant item |
| `weak` | Something matched, but nothing strongly relevant |
| `none` | The corpus was readable and nothing matched |
| `source_unavailable` | The corpus could not be read, or the service failed |

REST responses serialize exactly the same fields as before, so the `shared-types` contract is unchanged. `coverage`, `warnings` and `profile_id` appear only in MCP responses for now.

### Named study profiles

Each profile is a JSON file in `config/literature_profiles/`. They support the team document's experiment of trying two retrieval limits on the same corpus through the same tool:

| Profile | `limit` | `max_chars` |
|---|---|---|
| `hypothesis_support` | 5 | 3000 |
| `hypothesis_support_wide` | 10 | 3000 |

### The evidence-review skill

[`skills/evidence-review/SKILL.md`](../skills/evidence-review/SKILL.md) tells any MCP-capable agent when to call the tool, how to read each coverage status, and how to cite (claim ID plus DOI or paper_slug). It also says never to present `weak` context as proof, and never to say "no evidence exists" when the source is unavailable. Four manual eval cases (one per status) are in [`skills/evidence-review/evals/`](../skills/evidence-review/evals/README.md).

### Hypothesis agent routing

`PolarisOrchestrator.dispatch` sends `evidence_packet` tasks through the MCP tool over an in-memory session. Everything around that is unchanged: the "evidence is thin, so search further" retrieval loop in `literature_evidence`, retrieval jobs, waits and attempts.

- If the **MCP connection itself** fails, the orchestrator logs a warning and calls the service directly.
- If the **literature service** fails, the request fails with the error and a warning is logged, as before this work.
- If the **corpus is missing**, the answer is an empty "no evidence" result, as before, and it is now logged.

### Code reorganization

| Before | After |
|---|---|
| `app/tools/literature_agent_service.py` (1,389 lines) | `app/literature/`: `config.py`, `jobs.py`, `search.py`, `packet.py`, `schemas.py`, `profiles.py`, `service.py` |
| `app/tools/mcp_literature_client.py` | `app/mcp/controller_client.py` |
| `app/watcher/orchestrator_mcp.py` (not watcher code) | `app/mcp/controller_orchestrator.py` |
| none | `app/mcp/server.py`, `tools/literature.py`, `client.py` (in-memory client), `http.py` (HTTP mount and auth) |

The old import paths still work through small forwarding modules. Each new module opens with a docstring saying what it owns. The two `controller_*` modules talk to the extraction controller's own embedded MCP server, not the POLARIS server.

## Decisions

### Made by the team

| Decision | Choice |
|---|---|
| What "optimize" means for this phase | Reuse by other agents, plus readability for other teams |
| Which agents should reuse it | Both POLARIS's own agents and outside apps, starting with the Hypothesis agent |
| How Hypothesis reaches the tool | One server object; Hypothesis connects in memory, outside apps over HTTP (rejected: Hypothesis over HTTP to itself, or a separate server process) |
| Where the "search further" decision lives | Stays in code this phase; moving it to an agent or skill is phase two, with CrewAI |
| Can outside callers trigger the controller subprocess? | No. They get the in-process search |
| Login for outside apps | Supabase session tokens for now; long-lived API keys later |

### Made during implementation

Each of these was recorded with its cost if wrong. All were checked again in the final whole-branch review.

- **Fewer arguments than REST.** The tool takes an optional `limit`, so Hypothesis keeps its per-step limits of 2, 4 and 5. It takes no `max_chars`: the profile's 3,000 applies, which is what every Hypothesis call already uses.
- **The answer is a superset of the old dict.** It is serialized without injecting defaults, so code that reads the old fields sees them unchanged.
- **The tool returns the answer dict and advertises the `EvidencePacket` schema.** Returning the model object would have made the SDK add default fields and broken parity with the direct call.
- **A new corpus check.** `source_unavailable` needs an explicit check that the corpus folder exists, because a missing folder used to return an empty result silently.
- **`/mcp` hardening:**
  - DNS-rebinding protection stays on. Deployments list their domain in `MCP_ALLOWED_HOSTS`.
  - When `AUTH_DISABLED=true`, `/mcp` accepts only `localhost` / `127.0.0.1` Host headers.
  - Queries are capped at 4,000 characters, matching REST.
- **The background evidence-job endpoint** that the apps poll was left as it was.
- **One existing test now takes a different path.** `test_orchestrator_evidence_contract` passes unedited. Without a local corpus it now gets a `source_unavailable` answer through MCP; a new test covers the path it used to exercise.

## Testing

- **Suite:** 345 passed, 14 skipped, 0 failed on the merged branch (with `POLARIS_SHARED_TYPES_DIR` pointing at `shared-types`, so the API contract test runs). The baseline before this work was 280 passed and 15 skipped without that variable.
- **New tests:** about 60, in `tests/literature/` and `tests/mcp/`. Highlights:
  - Parity: the internal path matches `write_evidence_packet`, and the external path matches `evidence_packet`.
  - Each of the four coverage statuses, and that every claim cites a source in the packet.
  - Profile loading and path-traversal rejection, plus the `limit` clamp and the query-length cap.
  - The in-memory client works inside a running event loop.
  - `/mcp` returns 401 for a missing or bad token and 421 for a disallowed host. It stays loopback-only when auth is off.
  - A real end-to-end call over uvicorn and the SDK's HTTP client proves outside callers start no subprocess and write no files.
  - Hypothesis routing, including the fallback when the transport fails.
- **Existing tests:** every test from before this work passes **unedited**, including the Hypothesis literature-gate tests.
- **Skipped (14), deliberate and unrelated:** 12 in `tests/phase_mapper/test_spin_coating_optimization.py` (a later sub-project) and 2 in `tests/phase_mapper/test_xrd_processing.py` (they need the external XRD fitting app).
- **Warnings, pre-existing and unrelated:** a normal run shows 5, from `tests/db/`, `tests/phase_mapper/` and `tests/graph/`:
  - an asyncio "no current event loop" deprecation in `app/tools/database.py:94`
  - an unregistered `@pytest.mark.slow`
  - an aiosqlite thread exception
  - an informational Rb/DMA substitution message

  With Python's full warnings on, about 70 more appear, mostly aiosqlite connections that aren't closed in the phase-mapper and database tests. None come from `tests/mcp/` or `tests/literature/`.
- **Not yet run:** the skill's eval cases against a real model (manual this phase), a Docker image build, and a deployed `/mcp`.

## Deploying

- **Turn login on.** Set `AUTH_DISABLED=false` for `/mcp` to be reachable from a non-loopback host. `render.yaml` currently ships `true`. With auth off, the localhost-only rule is a Host-header check, not a network restriction.
- **Allow your domain.** Add it to `MCP_ALLOWED_HOSTS`, or `/mcp` rejects requests with 421.
- **Clients use `/mcp/`,** with the trailing slash.
- **Provide a corpus in Docker.** The image ships the profiles but not the `literature_agent/` corpus or controller, so the tool reports `source_unavailable` in a container until a corpus is provided.
- **Avoid the port-8000 clash.** The legacy controller endpoint default `http://127.0.0.1:8000/mcp` collides with POLARIS's own `/mcp` if the backend runs on port 8000.

Details are in [DEPLOY.md](./DEPLOY.md) and [literature-agent.md](./literature-agent.md#deployment-notes).

## Still open

**Before any user-scoped MCP tool ships:**
- Bind MCP sessions to the authenticated user. Today any authenticated caller holding another session's ID could attach to its stream; the only tool is read-only.
- Pass the auth error status through: an unconfigured server currently returns 401, where REST returns 503.
- Add `WWW-Authenticate: Bearer` to 401 responses.

**Phase two (from the team document):**
- Let an agent decide when to search further, with retrieval tools and CrewAI for deeper reviews.
- Wrap the other agents' tools.
- Long-lived API keys for outside apps.

**Smaller follow-ups:**
- Strip absolute server paths (`summary_path`, `provenance.work_dir` and similar) from answers to outside callers.
- Wire `extraction_profile` through to the controller. It is validated but reserved today.
- Make the in-memory timeout bound a running tool call.
- Clearer errors for malformed profile files, and reject unknown keys in them.
- Close aiosqlite connections in the phase-mapper and database tests, and register the `slow` pytest marker.
- Quiet the SDK's ClosedResourceError log line on session close.
- Run the skill's eval cases against a model, and narrow phrase checks that can fail correct answers.
- Re-split `app/literature/service.py` (about 740 lines; the class was moved unchanged).

## How it was built

The team document was turned into a design spec through a short Q&A with the team. The spec was reviewed by an independent reader before approval, and the approved spec was turned into an 8-task plan. Each task was:

1. built test-first by a fresh agent;
2. reviewed against the spec and for quality by a separate reviewer;
3. sent back for fixes when needed.

Three tasks needed a fix round:
- the Docker image didn't ship the profiles;
- a literature-source failure was being treated silently as "no evidence";
- after a final whole-branch review, the MCP tool's query length needed capping and `/mcp` needed hardening.
