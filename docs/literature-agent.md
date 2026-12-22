# Literature agent

The literature agent searches the local paper corpus, runs extraction stages as background jobs and builds evidence packets for the hypothesis agent. The backend owns it: web, desktop and mobile only call the `/api/v1/literature` endpoints. Agents, inside POLARIS or outside it, can also read evidence through the [MCP tool](#mcp-tool-and-skill).

For the extraction pipeline itself (stages, models, knowledge graph), see [`literature_agent/docs/README_LITERATURE_AGENT_PIPELINE.md`](../literature_agent/docs/README_LITERATURE_AGENT_PIPELINE.md). For the December 2026 review that produced this setup, see [literature-agent-review-2026-12.md](./literature-agent-review-2026-12.md). For the record of how the MCP tool and skill were built, the decisions behind them and what is still open, see [literature-mcp-tool-2026-12.md](./literature-mcp-tool-2026-12.md).

## How it fits together

```
web / desktop (Next.js + Electron)   mobile (Expo)
            \                         /
             /api/v1/literature/*   (app/api/v1/literature.py)
                        |
             LiteratureAgentService (app/literature/service.py)
               |                |                    |
          local search     job records          evidence packets
         (summaries,     (job_dir/*.json,      (controller stage, or
          metadata)       owner, status)        local fallback)
                                |
             literature_agent_job_runner.py  ->  extraction controller
             (one subprocess per job, own process group)
```

- **Search** reads the sanitized summaries and paper metadata from the work directory. Results are cached by file modification time, so repeat searches don't re-read the corpus.
- **Jobs** are subprocesses started by `literature_agent_job_runner.py`, which runs one stage of the controller. Each job is a JSON record in `job_dir`. Jobs survive an API restart: the record is re-checked against the process on every read.
- **The hypothesis agent** starts retrieval jobs with no owner. These are *system jobs*, shared by everyone (see [Ownership](#ownership)). If the orchestrator gives up waiting on one, it cancels it.

## Module map

| Path | What it holds |
|---|---|
| `app/literature/__init__.py` | The public names other code should import |
| `app/literature/config.py` | `LiteratureAgentConfig`, path roots, allowed stages and extraction profiles, folder relocation |
| `app/literature/jobs.py` | Job records, process liveness, log tails |
| `app/literature/search.py` | Query plans, ranking and the cached summary reads |
| `app/literature/packet.py` | Turns search results into citable claims and rates coverage |
| `app/literature/schemas.py` | Typed `EvidencePacket`, claims and coverage |
| `app/literature/profiles.py` | Loads study profiles |
| `app/literature/service.py` | `LiteratureAgentService`, the facade over the modules above |
| `app/mcp/server.py` | The one POLARIS MCP server object, `polaris` |
| `app/mcp/tools/literature.py` | The `literature_get_evidence` tool |
| `app/mcp/client.py` | In-memory client POLARIS agents use to call the server |
| `app/mcp/http.py` | Streamable HTTP transport, bearer auth, host checks |
| `app/mcp/controller_client.py` | Client for the extraction controller's own embedded MCP server, not POLARIS's |
| `app/mcp/controller_orchestrator.py` | Small FastAPI app over that controller client |

The old paths `app/tools/literature_agent_service.py`, `app/tools/mcp_literature_client.py` and `app/watcher/orchestrator_mcp.py` are compatibility shims. New code should import from `app.literature` and `app.mcp`.

## MCP tool and skill

### The tool

`literature_get_evidence(query, profile_id="hypothesis_support", limit=None)` returns a cited evidence packet. It is read-only: it never starts extraction jobs or changes the corpus. `limit` overrides the profile's paper count and is kept between 1 and 20.

The response is an `EvidencePacket` (`app/literature/schemas.py`): `query`, `profile_id`, `papers`, `relationships`, `claims`, `coverage`, `warnings`, `formatted_context` and `provenance`. `coverage` has `status`, `strong_count`, `claim_count`, `paper_count` and `relationship_count`.

| `coverage.status` | Meaning |
|---|---|
| `strong` | At least one paper or relationship directly matches the full query |
| `weak` | Only related or partial matches; background, not proof |
| `none` | The corpus was searched and nothing relevant was found |
| `source_unavailable` | The corpus could not be read (see `warnings`). Not evidence of absence |

Which retrieval runs depends on the transport:

- **The Hypothesis agent** connects in memory (`app/mcp/client.py`) and gets the controller run, which writes its packet under `work_dir/evidence_packets/`. If the controller fails, the packet comes from local summaries and a warning says why. If the MCP session itself fails, the orchestrator calls the service directly.
- **Outside apps** connect over HTTP and get the in-process search. No controller runs, and a warning in the packet says so.

### Study profiles

A profile is one JSON file in `config/literature_profiles/`; the file name is the profile ID. `limit` sets the paper count and `max_chars` caps `formatted_context`. A profile also needs `description` and `extraction_profile`. `extraction_profile` is reserved for now: it is validated but not used, and both shipped profiles set `hypothesis_support`. Set `POLARIS_LITERATURE_PROFILES_DIR` to load profiles from another folder.

| Profile | `limit` | `max_chars` |
|---|---|---|
| `hypothesis_support` | 5 | 3000 |
| `hypothesis_support_wide` | 10 | 3000 |

### Connecting an outside app

- **URL:** `https://<your-domain>/mcp/` (streamable HTTP), or `http://localhost:<port>/mcp/` locally. Keep the trailing slash: `/mcp` answers with a 307 redirect.
- **Auth:** send `Authorization: Bearer <Supabase session JWT>`. Session tokens expire within hours, so the app needs a fresh one after that. Long-lived API keys are a later phase. With auth disabled on the backend, no token is needed, but `/mcp` is then loopback-only: it accepts only `localhost` / `127.0.0.1` in the `Host` header and ignores `MCP_ALLOWED_HOSTS`. This checks the header, not the network.
- **Allowed hosts:** DNS-rebinding protection is on. A deployment must list its domain in `MCP_ALLOWED_HOSTS` (comma-separated; default `localhost,127.0.0.1,localhost:*,127.0.0.1:*`). Setting it replaces the default. `example.org` matches a request with no port in its `Host` header (the usual case on 80 and 443); `example.org:*` matches any explicit port.

### Deployment notes

- **Port clash:** the extraction controller's endpoint defaults to `http://127.0.0.1:8000/mcp` (`LITERATURE_MCP_ENDPOINT`). If the POLARIS backend runs on port 8000, that address is POLARIS's own `/mcp`. Point the variable at the controller's port.
- **Docker:** the image ships the study profiles but not the `literature_agent/` corpus or controller. In the container the tool reports `source_unavailable` unless you provide a corpus (a `work_dir` with `paper_summaries_text/`, set through `POLARIS_LITERATURE_CONFIG`).

### The skill

[`skills/evidence-review/SKILL.md`](../skills/evidence-review/SKILL.md) tells an agent when to call the tool, how to read each coverage status and how to cite. It names no agent framework, so any MCP-capable agent can use it. Manual eval cases are in [`skills/evidence-review/evals/`](../skills/evidence-review/evals/README.md).

## Endpoints

All paths are under `/api/v1`. The OpenAPI contract is in `shared-types/openapi/polaris-v1.yaml` (tag `literature`).

| Method and path | What it does | Notes |
|---|---|---|
| `GET /literature/health` | Corpus counts, active jobs, config errors, relocated folders | `active_jobs` counts queued and running jobs you can see |
| `POST /literature/search` | Search the local corpus | `query` non-blank, ≤ 2000 chars; `limit` 1–50 |
| `POST /literature/evidence_jobs` | Start an evidence packet build | Returns 202 with `job_id`; 429 at the job cap |
| `GET /literature/evidence_jobs/{job_id}` | Status of an evidence build, with the packet once done | `packet` is `null` while queued or running |
| `POST /literature/evidence_packet` | Build a packet and wait for it | **Deprecated.** Can block for up to 3 minutes. Use `evidence_jobs` |
| `POST /literature/start_stage` | Launch an extraction stage | 429 at the job cap |
| `GET /literature/jobs` | Your jobs plus system jobs, newest first | Latest 50 |
| `GET /literature/jobs/{job_id}` | One job, with log tail, `owner` and `can_cancel` | 404 for another user's job |
| `DELETE /literature/jobs/{job_id}` | Cancel a job | 403 for system jobs |

Stages: `extract_batch`, `vision_pass`, `sanitize_summaries`, `integrate_and_model`, `knowledge_graph`, `evidence_packet`. Extraction profiles: `hypothesis_support`, `general_literature`, `pce_stability_modeling` (`none` is accepted by the backend but not offered in the apps).

`start_stage` also checks `max_papers` (1–1000), `family_gating` (`strict`, `moderate` or `off`) and that `search_query` is not blank.

### Evidence jobs

1. The client posts `{query, limit, max_chars}` to `/literature/evidence_jobs` (`limit` 1–20, `max_chars` 1000–50000).
2. The backend starts an `evidence_packet` job that writes to its own folder, `work_dir/evidence_packets/<job_id>`.
3. The client polls `GET /literature/evidence_jobs/{job_id}` (the apps poll every 2 seconds).
4. When the job finishes, the backend checks that the packet matches the query and adds paper metadata. If the controller found no citable claims, the backend builds the packet from local summaries instead.
5. If the job failed, the client still gets a packet built from local summaries. The packet's fallback reason gives the exit code and the end of the job log.

The finished packet is saved as `final_packet.json` in the job's folder, so later polls don't rebuild it.

## Ownership

Every job records `owner_id`, the signed-in user who launched it.

- You see your own jobs and system jobs. Another user's job returns 404, as if it doesn't exist.
- System jobs (`owner_id` empty) are started by the hypothesis agent and shared. They show as "Shared system job" in the apps and can't be cancelled from the API (403).
- Jobs created before ownership existed have no owner, so they show up as system jobs.

## Job cap

Each user can have at most 3 queued or running jobs at once. A launch past that returns **429** with a `Retry-After: 30` header and a readable message, which the apps show as is. System jobs don't count toward anyone's cap. Cancelling a job frees its slot right away.

Change the cap with `LITERATURE_AGENT_MAX_ACTIVE_JOBS_PER_USER`.

## Job lifecycle

- Each job runs in its own process group (POSIX `start_new_session`). Cancelling kills the job's group, never the API's own.
- Finished processes are reaped, so they don't linger as zombies and look alive.
- A job whose process has exited is settled on the next read: `completed` on exit code 0, otherwise `failed`. A missing exit code counts as failed.
- On Windows, liveness is checked with `OpenProcess`/`GetExitCodeProcess`. Never use `os.kill(pid, 0)` there: on Windows it kills the process.

## Data folders

Paths come from the literature config (`POLARIS_LITERATURE_CONFIG` points at it). At startup the backend checks that the work, job and output folders are writable. Any that aren't (for example inside a read-only desktop app bundle) are moved to a per-user data folder:

| Platform | Folder |
|---|---|
| Any, if set | `$POLARIS_DATA_DIR/literature_agent` |
| macOS | `~/Library/Application Support/POLARIS/literature_agent` |
| Windows | `%LOCALAPPDATA%/POLARIS/literature_agent` |
| Linux | `$XDG_DATA_HOME/polaris/literature_agent` (default `~/.local/share/polaris/literature_agent`) |

The original corpus stays searchable read-only, and its paper metadata is merged in. `GET /literature/health` lists any moved folders under `relocated_paths`.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `POLARIS_LITERATURE_CONFIG` | bundled config | Literature config file to load |
| `POLARIS_LITERATURE_PROFILES_DIR` | `config/literature_profiles` | Folder of study profiles |
| `MCP_ALLOWED_HOSTS` | `localhost,127.0.0.1,localhost:*,127.0.0.1:*` | Host headers `/mcp` accepts (with auth on) |
| `LITERATURE_MCP_ENDPOINT` | `http://127.0.0.1:8000/mcp` | The extraction controller's MCP server (not POLARIS's) |
| `POLARIS_DATA_DIR` | platform folder above | Where unwritable folders are moved |
| `LITERATURE_AGENT_MAX_ACTIVE_JOBS_PER_USER` | `3` | Job cap per user |
| `POLARIS_SHARED_TYPES_DIR` | `../shared-types` | Spec location for the drift test |
| `POLARIS_REQUIRE_SHARED_TYPES` | unset | `1` makes a missing spec fail the drift test instead of skipping (CI sets this) |

## The extraction controller

`literature_agent/controller/literature_agent_full_end_to_end_v21_3_english_sanitizer.py` keeps most of its logic as two programs stored in string constants: `_LITERATURE_AGENT_SOURCE` (about 10,300 lines) and `_INTEGRATION_BRIDGE_SOURCE` (about 1,000 lines). They are written to disk and run at runtime, so normal linting never sees them.

`tests/test_literature_controller_integrity.py` covers that gap. It pulls both programs out of the file and checks that they compile, contain no stray control characters, use only names that are defined, and that the section-boost patterns match real headings.

When editing the controller:

- **Keep its line endings.** The file has a few CRLF lines. Editors and Python text mode can quietly rewrite them, which turns a small change into a whole-file diff. Check `git diff --stat` before committing.
- **Watch escapes in the embedded strings.** A `\b` meant as a regex word boundary must be written `\\b` inside the string. Written as `\b`, it becomes a backspace character and the pattern never matches. This happened before; the integrity test now catches it.
- The embedded programs still hold older copies of some functions (later definitions win) and about 40 `except: pass` blocks. They're not known bugs, but they make failures quiet.

## Tests

```bash
pytest tests/ -q
```

| File | Covers |
|---|---|
| `tests/test_literature_api.py` | Endpoint behaviour with a mocked service |
| `tests/test_literature_workflow_regressions.py` | Job lifecycle: settling, reaping, cancelling, listing, caches |
| `tests/test_literature_ownership_and_paths.py` | Ownership, folder relocation, and the API ↔ spec drift test |
| `tests/test_literature_evidence_jobs.py` | Evidence jobs, fallbacks, privacy and the job cap |
| `tests/test_literature_controller_integrity.py` | The embedded controller programs |
| `tests/literature/` | Package layout, profiles, schemas and coverage |
| `tests/mcp/` | The MCP tool, HTTP mount, orchestrator routing and skill assets |

The drift test compares the literature routes and models with `shared-types`. When you change an endpoint or model, update `shared-types/openapi/polaris-v1.yaml` in the same change, then sync the app types (see the shared-types README).
