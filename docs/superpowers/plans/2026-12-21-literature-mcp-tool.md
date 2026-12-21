# Literature Evidence MCP Tool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expose the literature evidence service as a read-only MCP tool, `literature_get_evidence`, that the Hypothesis agent (in memory) and outside agent apps (HTTP at `/mcp`) can both use. Ship an evidence-review skill, and reorganize the literature code so other teams can read it.

**Architecture:** The 1,389-line `app/tools/literature_agent_service.py` becomes an `app/literature/` package, with a shim left at the old path. One FastMCP server, `polaris`, lives in `app/mcp/`. Its tool picks the service path by transport: in-memory callers use `write_evidence_packet` (the controller), and HTTP callers use the in-process `evidence_packet`. `PolarisOrchestrator.dispatch` sends `evidence_packet` tasks through an in-memory MCP session and falls back to a direct call if the transport fails. The thin-evidence retrieval loop doesn't change.

**Tech Stack:** Python 3.12, FastAPI, Pydantic v2, MCP Python SDK (`mcp` 1.x, `FastMCP`), pytest.

**Spec:** `docs/superpowers/specs/2026-12-21-literature-mcp-tool-design.md`

## Global Constraints

- All work happens on branch `feat/literature-mcp-tool`, in worktree `backend-api/.worktrees/feat-literature-mcp-tool`.
- Python: `PY=/Users/arielthompson/Documents/POLARIS/backend-api/.venv/bin/python`. Run every test as `$PY -m pytest …` from the worktree root.
- Baseline: 280 passed, 15 skipped. Every existing test must keep passing **unchanged**. Only import paths may change, and only where a shim can't cover it.
- The `shared-types` contract doesn't change. The REST response fields of `EvidencePacketResponse` and `EvidenceClaim` serialize exactly as they do today.
- No logic changes in ranking, enrichment, jobs, job cap, ownership, or the orchestrator retrieval loop.
- The MCP surface is read-only. It has no tools that start jobs.
- An external (HTTP) MCP call never starts a subprocess and never writes files.
- Coverage status values: `strong`, `weak`, `none`, `source_unavailable`.
- Profiles:
  - `hypothesis_support`: `limit=5`, `max_chars=3000`, `extraction_profile="hypothesis_support"`.
  - `hypothesis_support_wide`: identical except `limit=10`.
- The `limit` override is bounded to 1–20.
- `/mcp` uses the same bearer check as REST (Supabase JWT, and `auth_disabled` is honored).
- Every new module opens with a one-paragraph docstring saying what it owns.

## Review Focus

1. **A blank or whitespace query sent through MCP** should return a clear tool error, the way REST returns 400, not a crash or an empty "none" packet. Test added in Task 4.
2. **The in-memory helper called from a thread that already runs an event loop** (an async FastAPI route or a LangGraph node) should still work, not raise "asyncio.run() cannot be called from a running event loop". Test added in Task 4.
3. **An expired or garbage token on `/mcp`** should give 401, not 500. Test added in Task 5.
4. **An out-of-range `limit`** (0, -3, 100) should be clamped to 1–20, not passed through or rejected. Test added in Task 4.
5. **A relocated `work_dir` whose corpus lives only in `seed_work_dir`** (desktop app) should count as available, not `source_unavailable`. Test added in Task 2.

---

### Task 1: Split the service into the `app/literature/` package (behavior-preserving move)

**Files:**
- Create:
  - `app/literature/__init__.py`
  - `app/literature/config.py`: `LiteratureAgentConfig`, path roots, `STAGES`, `EXTRACTION_PROFILES`, `_ensure_writable_paths`, `_is_writable_dir`, `default_data_dir`
  - `app/literature/jobs.py`: `LiteratureJob`, `UnknownJobError`, `_pid_exists`, `_windows_pid_alive`, `_log_tail`
  - `app/literature/search.py`: stopword sets, `_evidence_terms`, `_rank_evidence_documents`, ontology helpers, `build_literature_query_plan`, `query_plan_matches_text`, `_read_summaries_cached`, `_excerpt`, `_title_from_summary`, `_normalize_query`, `_build_external_search_query`
  - `app/literature/packet.py`: `_enrich_evidence_packet`, `_summary_payload_for_paper`, `_as_text_list`, `_latest_evidence_packet`
  - `app/literature/service.py`: the `LiteratureAgentService` class, unchanged
- Modify:
  - `app/tools/literature_agent_service.py`: becomes a shim that re-exports every public and underscore name the old module had
  - `app/tools/literature_agent_cli.py:8`: import from `app.literature`, with a `sys.path` fallback so it still runs as a script
- Test: `tests/literature/test_package_layout.py`

**Interfaces:**
- Produces:
  - `from app.literature import LiteratureAgentConfig, LiteratureAgentService, LiteratureJob, UnknownJobError, build_literature_query_plan, query_plan_matches_text`
  - The old path `app.tools.literature_agent_service` exports the *same objects* (identity, not copies).

Move notes:
- `_BACKEND_ROOT = Path(__file__).resolve().parents[2]` stays correct at `app/literature/config.py`, because it's at the same depth.
- In the service, the job runner path `Path(__file__).with_name("literature_agent_job_runner.py")` must become an explicit `app/tools/literature_agent_job_runner.py` path. The runner doesn't move.
- Keep the `agent_contract` try/except import.

- [ ] **Step 1: Write the failing test** `tests/literature/test_package_layout.py`

```python
import app.tools.literature_agent_service as old
from app import literature as new
from app.literature import service, config

def test_old_path_reexports_same_objects():
    for name in ["LiteratureAgentConfig", "LiteratureAgentService", "LiteratureJob", "UnknownJobError",
                 "build_literature_query_plan", "query_plan_matches_text", "_enrich_evidence_packet",
                 "_rank_evidence_documents", "STAGES", "EXTRACTION_PROFILES"]:
        assert getattr(old, name) is getattr(new, name)

def test_paths_resolve_from_new_location():
    assert config._BACKEND_ROOT.joinpath("app").is_dir()
    assert service._JOB_RUNNER.name == "literature_agent_job_runner.py" and service._JOB_RUNNER.is_file()
```

- [ ] **Step 2:** Run `$PY -m pytest tests/literature/test_package_layout.py -v`. Expected: FAIL (`No module named 'app.literature'`).
- [ ] **Step 3:** Move the code into the five modules as listed. Add `_JOB_RUNNER = _BACKEND_ROOT / "app" / "tools" / "literature_agent_job_runner.py"` in `service.py` and use it where `with_name(...)` was used. `app/literature/__init__.py` re-exports the public names. Reduce the old module to `from app.literature.<module> import …` lines. Add `tests/literature/__init__.py` if the test layout needs it.
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: the 280 baseline tests plus the 2 new ones pass, with 15 skipped and 0 failed.
- [ ] **Step 5:** Commit: `refactor: split literature agent service into app/literature package`

---

### Task 2: Shared evidence schema, coverage status and corpus check

**Files:**
- Create: `app/literature/schemas.py`
- Modify:
  - `app/literature/packet.py`: add `compute_coverage`
  - `app/literature/service.py`: add `corpus_available`
  - `app/api/v1/literature.py:120-139`: import `EvidenceClaim` from the schema; derive `EvidencePacketResponse` from the schema's common fields
- Test: `tests/literature/test_schemas_and_coverage.py`

**Interfaces:**
- Produces (`app/literature/schemas.py`, Pydantic v2):
  - `CoverageStatus = Literal["strong", "weak", "none", "source_unavailable"]`
  - `EvidencePaper(BaseModel, extra="allow")`: `paper_slug: str`, `title: str | None = None`, `doi: str | None = None`, `summary_excerpt: str | None = None`, `strong_relevance_passed: bool = False`. These are today's field names; the other ranking fields come through as extras.
  - `EvidenceClaim(BaseModel, extra="allow")`: the exact fields now in `api/v1/literature.py:120-129`.
  - `EvidenceCoverage`: `status: CoverageStatus`, `strong_count: int = 0`, `claim_count: int = 0`, `paper_count: int = 0`, `relationship_count: int = 0`.
  - `EvidencePacket(BaseModel, extra="allow")`: `query: str`, `profile_id: str | None = None`, `papers: list[EvidencePaper] = []`, `relationships: list[dict] = []`, `claims: list[EvidenceClaim] = []`, `coverage: EvidenceCoverage`, `warnings: list[str] = []`, `formatted_context: str = ""`, `provenance: dict = {}`.
  - `EvidencePacket.from_service_dict(packet: dict, *, profile_id: str | None, corpus_ok: bool, warnings: list[str] = ()) -> EvidencePacket`. It builds coverage with `compute_coverage` and adds `provenance["controller_fallback_reason"]` to `warnings` when that key is present.
  - `EvidencePacket.to_service_dict() -> dict`: `model_dump(mode="json")`. It's a superset of the original dict, with every original key and value intact.
- Produces (`packet.py`): `compute_coverage(packet: dict, corpus_ok: bool) -> EvidenceCoverage`, following the rules table in spec §1.
  - Counts come from `provenance`, falling back to list lengths.
  - `strong_count` = `provenance["strong_evidence_count"]`, or 0 if absent.
- Produces (`service.py`): `LiteratureAgentService.corpus_available() -> bool`. It's true if `work_dir/paper_summaries_text` or `seed_work_dir/paper_summaries_text` is a readable directory.

- [ ] **Step 1: Write failing tests**

```python
def _pkt(strong=0, papers=0, rels=0):
    return {"query": "q", "papers": [{"paper_slug": f"p{i}"} for i in range(papers)],
            "relationships": [{}] * rels, "formatted_context": "", "provenance": {"strong_evidence_count": strong}}

def test_coverage_rules():
    assert compute_coverage(_pkt(strong=1, papers=1), True).status == "strong"
    assert compute_coverage(_pkt(strong=0, papers=2), True).status == "weak"
    assert compute_coverage(_pkt(rels=1), True).status == "weak"
    assert compute_coverage(_pkt(), True).status == "none"
    assert compute_coverage(_pkt(strong=1, papers=1), False).status == "source_unavailable"

def test_fallback_reason_becomes_warning():
    d = _pkt(papers=1); d["provenance"]["controller_fallback_reason"] = "boom"
    p = EvidencePacket.from_service_dict(d, profile_id="hypothesis_support", corpus_ok=True)
    assert p.coverage.status == "weak" and any("boom" in w for w in p.warnings)

def test_round_trip_keeps_original_keys(): ...
    # A dict with an extra paper field "score": 3.2 and provenance {"claim_ids": ["E1"]}:
    # to_service_dict() still has papers[0]["score"] == 3.2 and the same provenance.

def test_corpus_available_missing_dir(tmp_path):
    # work_dir without paper_summaries_text -> False

def test_corpus_available_from_seed_only(tmp_path):   # Review Focus 5
    # work_dir empty, seed_work_dir/paper_summaries_text exists -> True

def test_evidence_job_packet_fits_shared_schema(svc):  # spec: the job flow is validated, not rewired
    # Use the fixture/fake controller from tests/test_literature_evidence_jobs.py: start_evidence_job,
    # wait until it's done, then EvidencePacket.from_service_dict(evidence_job_result(id)["packet"], ...)
    # must validate, with no exception.
```

- [ ] **Step 2:** Run `$PY -m pytest tests/literature/test_schemas_and_coverage.py -v`. Expected: FAIL (import errors).
- [ ] **Step 3:** Implement the schema, `compute_coverage`, `corpus_available`, and re-point the REST models. `EvidencePacketResponse` keeps exactly `query, papers: list[dict], relationships, claims, formatted_context, provenance`. Don't add `coverage`, `warnings` or `profile_id` to it.
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: all pass, including the shared-types contract test in `tests/test_literature_ownership_and_paths.py`.
- [ ] **Step 5:** Commit: `feat: typed evidence packet schema with coverage status`

---

### Task 3: Named study profiles

**Files:**
- Create:
  - `config/literature_profiles/hypothesis_support.json`
  - `config/literature_profiles/hypothesis_support_wide.json`
  - `app/literature/profiles.py`
- Test: `tests/literature/test_profiles.py`

**Interfaces:**
- Produces:
  - `LiteratureProfile(BaseModel)`: `profile_id: str`, `description: str`, `limit: int` (1–20), `max_chars: int` (1000–50000), `extraction_profile: str` (must be in `EXTRACTION_PROFILES`).
  - `load_profile(profile_id: str) -> LiteratureProfile`. It raises `UnknownProfileError(ValueError)` with a message listing the valid IDs.
  - `list_profiles() -> list[str]`, sorted.
  - The profile directory defaults to `_BACKEND_ROOT / "config" / "literature_profiles"` and can be overridden with the env var `POLARIS_LITERATURE_PROFILES_DIR`.
  - Reject `profile_id`s that aren't `^[a-z0-9_]+$` before touching the filesystem, to block path traversal.

- [ ] **Step 1: Write failing tests**

```python
def test_builtin_profiles():
    assert list_profiles() == ["hypothesis_support", "hypothesis_support_wide"]
    base, wide = load_profile("hypothesis_support"), load_profile("hypothesis_support_wide")
    assert (base.limit, base.max_chars, base.extraction_profile) == (5, 3000, "hypothesis_support")
    assert wide.limit == 10 and wide.model_dump(exclude={"profile_id", "description", "limit"}) == \
        base.model_dump(exclude={"profile_id", "description", "limit"})

def test_unknown_profile_lists_valid_ids():
    with pytest.raises(UnknownProfileError, match="hypothesis_support"):
        load_profile("nope")

def test_profile_id_cannot_traverse():
    with pytest.raises(UnknownProfileError):
        load_profile("../literature_agent")
```

- [ ] **Step 2:** Run `$PY -m pytest tests/literature/test_profiles.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `profiles.py` and the two JSON files.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: named literature study profiles`

---

### Task 4: POLARIS MCP server, the literature tool and the in-memory client

**Files:**
- Modify: `pyproject.toml`, `requirements.txt`. Add `mcp>=1.10,<2`, then install with `$PY -m pip install "mcp>=1.10,<2"`.
- Create:
  - `app/mcp/__init__.py`
  - `app/mcp/server.py`
  - `app/mcp/tools/__init__.py`
  - `app/mcp/tools/literature.py`
  - `app/mcp/client.py`
- Modify:
  - `app/literature/service.py`: add a module-level `get_literature_service()`
  - `app/api/v1/literature.py:35-41`: `get_service` delegates to it, with the same cache-per-config-path behavior
- Test:
  - `tests/mcp/test_literature_tool.py`
  - `tests/mcp/conftest.py`: a fixture corpus, adapted from `_service()` in `tests/test_literature_evidence_jobs.py`, monkeypatched in as the shared service

**Interfaces:**
- Consumes: `EvidencePacket.from_service_dict`, `load_profile`, `LiteratureAgentService.corpus_available` / `write_evidence_packet` / `evidence_packet`.
- Produces:
  - `app.literature.service.get_literature_service() -> LiteratureAgentService`: cached per `POLARIS_LITERATURE_CONFIG`.
  - `app.mcp.server.polaris: FastMCP`: name `"polaris"`, `streamable_http_path="/"`. Tool groups are registered by `app.mcp.tools.literature.register(server)`.
  - Tool `literature_get_evidence(query: str, profile_id: str = "hypothesis_support", limit: int | None = None, ctx: Context) -> EvidencePacket`.
  - `app.mcp.tools.literature.get_evidence(query, profile_id, limit, *, external: bool) -> EvidencePacket`: the plain function behind the tool, so tests can call it directly.
  - `app.mcp.client.call_tool_in_memory(tool: str, arguments: dict, *, timeout: float = 240.0) -> dict`: returns the tool's structured result, and raises `McpTransportError` on session or protocol failure.
  - `app.mcp.client.get_evidence_in_memory(query: str, *, profile_id: str = "hypothesis_support", limit: int | None = None) -> EvidencePacket`.
  - `app.mcp.client.list_tools_in_memory() -> list[mcp.types.Tool]`.
  - `app.mcp.client.McpTransportError(RuntimeError)` and `app.mcp.client.McpToolError(RuntimeError)`.

Tool behavior:
1. Strip `query`; if it's empty, raise `ValueError("query is required")`.
2. Load the profile. `UnknownProfileError` propagates as a tool error.
3. `limit = max(1, min(limit if limit is not None else profile.limit, 20))`.
4. `external = ctx.request_context.request is not None`. HTTP sessions carry a Starlette request and in-memory sessions don't. Check this attribute in the installed SDK version, and if it differs, use the SDK's equivalent transport marker.
5. If `not corpus_available()`, return a `source_unavailable` packet with an empty corpus and a warning. Don't call the service.
6. Internal callers use `svc.write_evidence_packet(query, limit=limit, max_chars=profile.max_chars)`. External callers use `svc.evidence_packet(query, limit=limit)`, truncate `formatted_context` to `profile.max_chars`, and add the warning `"in-process search used (no controller run)"`.
7. If the service raises, return `source_unavailable` with `repr(exc)` as a warning.
8. Return `EvidencePacket.from_service_dict(...)`.

The tool docstring (which is its MCP description) says the tool is read-only, explains each of the four coverage statuses in one line, and says to cite the claim ID plus the DOI or paper_slug.

`call_tool_in_memory` runs in a **fresh thread** with its own `asyncio.run`, so it works whether or not the caller's thread has a running loop. Inside, it uses `mcp.shared.memory.create_connected_server_and_client_session(polaris._mcp_server)`, or the SDK's equivalent.

- [ ] **Step 1: Write failing tests** (`svc` = fixture service with one MAPbI3 humidity summary)

```python
def test_tool_is_discoverable():
    assert "literature_get_evidence" in [t.name for t in list_tools_in_memory()]

def test_internal_parity_with_write_evidence_packet(svc):
    direct = svc.write_evidence_packet("MAPbI3 humidity stability", limit=5, max_chars=3000)
    via = get_evidence_in_memory("MAPbI3 humidity stability").to_service_dict()
    for key in ("papers", "relationships", "claims", "formatted_context"):
        assert via[key] == direct[key]
    assert via["provenance"]["claim_ids"] == direct["provenance"]["claim_ids"]

def test_coverage_cases(svc, tmp_path, monkeypatch):
    assert get_evidence_in_memory("MAPbI3 humidity stability").coverage.status in {"strong", "weak"}
    assert get_evidence_in_memory("zzqx unrelated borophene").coverage.status == "none"
    # Point work_dir at a missing folder:
    assert get_evidence_in_memory("MAPbI3").coverage.status == "source_unavailable"
    # A fixture query that matches only partially gives "weak", and its warnings are surfaced.

def test_every_claim_cites_a_packet_source(svc):
    p = get_evidence_in_memory("MAPbI3 humidity stability")
    sources = {x.doi or x.paper_slug for x in p.papers} | {r.get("paper_id") for r in p.relationships}
    assert all(c.source_id in sources for c in p.claims)

def test_unknown_profile_is_tool_error(svc):
    with pytest.raises(McpToolError, match="hypothesis_support"):
        call_tool_in_memory("literature_get_evidence", {"query": "x", "profile_id": "nope"})

def test_blank_query_is_tool_error(svc):                      # Review Focus 1
    with pytest.raises(McpToolError, match="query is required"):
        call_tool_in_memory("literature_get_evidence", {"query": "   "})

@pytest.mark.parametrize("given,used", [(0, 1), (-3, 1), (100, 20), (2, 2), (None, 5)])
def test_limit_is_clamped(svc, monkeypatch, given, used):     # Review Focus 4
    # Spy on svc.write_evidence_packet and assert it received limit == used.

def test_wide_profile_returns_at_least_as_many(svc): ...

def test_works_inside_running_event_loop(svc):                # Review Focus 2
    async def inner():
        return get_evidence_in_memory("MAPbI3 humidity stability")
    assert asyncio.run(inner()).query == "MAPbI3 humidity stability"
```

`McpToolError` and `McpTransportError` are separate `RuntimeError` subclasses in `app/mcp/client.py`. `McpToolError` is raised when the tool result has `isError` set, and `McpTransportError` when the session or protocol fails. Keeping them separate lets callers fall back on transport failures only.

- [ ] **Step 2:** Run `$PY -m pytest tests/mcp/test_literature_tool.py -v`. Expected: FAIL (`No module named 'app.mcp'`).
- [ ] **Step 3:** Add the dependency, then implement `get_literature_service`, the server, the tool, and the client (`call_tool_in_memory`, `get_evidence_in_memory`, `list_tools_in_memory`, `McpTransportError`, `McpToolError`).
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: everything passes.
- [ ] **Step 5:** Commit: `feat: polaris MCP server with literature_get_evidence tool`

---

### Task 5: Mount `/mcp` over HTTP with bearer auth

**Files:**
- Create: `app/mcp/http.py`
- Modify: `app/main.py` (mount the app and add the session manager to `lifespan`)
- Test: `tests/mcp/test_http_mount.py`

**Interfaces:**
- Consumes: `polaris`, `get_settings`, `verify_supabase_jwt`, `AuthUser`.
- Produces: `create_mcp_http_app() -> ASGIApp`. It's `polaris.streamable_http_app()` wrapped in a small ASGI middleware that:
  - returns 401 JSON `{"detail": "Missing bearer token"}` when there's no token;
  - returns 401 when `verify_supabase_jwt` raises (any `HTTPException` or JWT error);
  - lets everything through when `settings.auth_disabled`.

  In `main.py`: `app.mount("/mcp", create_mcp_http_app())`, and inside `lifespan`, `async with polaris.session_manager.run():` around the existing `yield`. Confirm that `/api/v1/mcp/orchestrate` still routes.

- [ ] **Step 1: Write failing tests.** Build a minimal FastAPI app in the test with the mount and the session-manager lifespan, not the full `app.main`, because the full app starts the checkpointer.

```python
def test_missing_token_401(client): assert client.post("/mcp/", json=INIT).status_code == 401

def test_bad_token_401_not_500(client, monkeypatch):        # Review Focus 3
    # Make verify_supabase_jwt raise HTTPException(401) and also a plain jwt error; both give 401.

def test_external_call_uses_in_process_path_and_spawns_nothing(svc, monkeypatch):
    # auth_disabled=True. Monkeypatch subprocess.run in app.literature.service to fail the test if
    # it's called. Call the tool through mcp.client.streamable_http.streamablehttp_client against the
    # in-test server (httpx ASGI transport, or uvicorn on a free port if the SDK client needs a real socket).
    # Then assert:
    #   - no subprocess was started;
    #   - no work_dir/evidence_packets dir exists;
    #   - the "in-process search used" warning is present;
    #   - papers/claims equal svc.evidence_packet(query, limit=5) after max_chars truncation.

def test_api_routes_still_mounted(): # /api/v1/mcp/orchestrate is present in app.main.app.routes
```

- [ ] **Step 2:** Run `$PY -m pytest tests/mcp/test_http_mount.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `http.py` and the `main.py` changes.
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: everything passes.
- [ ] **Step 5:** Commit: `feat: serve polaris MCP over HTTP at /mcp with bearer auth`

---

### Task 6: Route Hypothesis evidence through MCP

**Files:**
- Modify: `app/tools/polaris_orchestrator.py`
  - `__init__` registers `get_literature_service()` instead of `LiteratureAgentService()`.
  - `dispatch` sends `(literature_agent, evidence_packet)` through MCP.
- Test: `tests/mcp/test_orchestrator_routing.py`

**Interfaces:**
- Consumes: `get_evidence_in_memory`, `McpTransportError`, `get_literature_service`.
- Produces: `PolarisOrchestrator._evidence_via_mcp(task: AgentTask) -> AgentResult`.
  - `dispatch` calls it when `task.agent_id == "literature_agent" and task.action == "evidence_packet"` **and** the registered literature agent `is get_literature_service()`. A custom-registered agent keeps the direct path.
  - It calls `get_evidence_in_memory(query, profile_id="hypothesis_support", limit=payload["limit"])` and returns `AgentResult(status="completed", data=packet.to_service_dict())`.
  - On `McpTransportError`, it logs a warning and returns `agent.execute_task(task)`. `McpToolError` results come back `failed` with the error, as today's `dispatch` does for exceptions.

Why the routing goes in `dispatch`: the gate tests in `tests/test_hypothesis_literature_gate.py` replace `orchestrator.dispatch` and assert the `"evidence_packet"` call sequence. Routing inside `dispatch` leaves them untouched, along with `literature_evidence` and its retrieval loop. And `test_orchestrator_evidence_contract` monkeypatches `write_evidence_packet` on `orchestrator.agents["literature_agent"]`, which is the same shared instance the tool uses.

Known, accepted difference: the MCP tool uses the profile's `max_chars=3000` rather than the task's `max_chars`. The only production caller, `socratic.get_local_literature_context`, passes 3000, and `literature_evidence` re-truncates to its own `max_chars` at the end.

- [ ] **Step 1: Write failing tests**

```python
def test_evidence_dispatch_goes_through_mcp(svc, monkeypatch):
    calls = []
    monkeypatch.setattr("app.tools.polaris_orchestrator.get_evidence_in_memory",
                        lambda q, **kw: calls.append((q, kw)) or EvidencePacket.from_service_dict(
                            {"query": q, "formatted_context": "x", "provenance": {}}, profile_id="hypothesis_support", corpus_ok=True))
    r = PolarisOrchestrator().dispatch(AgentTask("literature_agent", "evidence_packet", {"query": "q", "limit": 4}))
    assert r.status == "completed" and calls == [("q", {"profile_id": "hypothesis_support", "limit": 4})]
    assert r.data["coverage"]["status"] == "none"

def test_transport_failure_falls_back_to_direct(svc, monkeypatch):
    # get_evidence_in_memory raises McpTransportError, so svc.write_evidence_packet is called once and the status is "completed".

def test_other_actions_bypass_mcp(svc, monkeypatch):
    # The job_status dispatch never calls get_evidence_in_memory.
```

- [ ] **Step 2:** Run `$PY -m pytest tests/mcp/test_orchestrator_routing.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the changes in `polaris_orchestrator.py`.
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: everything passes, including `tests/test_hypothesis_literature_gate.py` and `tests/test_literature_agent_service.py::test_orchestrator_evidence_contract` with no changes.
- [ ] **Step 5:** Commit: `feat: hypothesis evidence goes through the polaris MCP tool`

---

### Task 7: Bring the existing controller-MCP pieces under `app/mcp/`

**Files:**
- Move (with `git mv`):
  - `app/tools/mcp_literature_client.py` → `app/mcp/controller_client.py`
  - `app/watcher/orchestrator_mcp.py` → `app/mcp/controller_orchestrator.py`
- Create shims at both old paths that re-export everything.
- Modify:
  - `app/api/v1/mcp.py:9`: import from `app.mcp.controller_orchestrator`
  - `app/mcp/controller_orchestrator.py`: update its own client import
  - `app/mcp/controller_orchestrator.py`: fix the `__package__` sys.path bootstrap so `parents[...]` still reaches the backend root
- Test: `tests/mcp/test_controller_modules_moved.py`

Each module docstring says which server it talks to: "the LiteratureAgent controller's embedded FastMCP server, not the POLARIS MCP server in `app/mcp/server.py`".

- [ ] **Step 1: Write the failing test.** For each old path, assert it re-exports the same objects as the new path: `MCPLiteratureClient`, `MCPConnectionError`, `OrchestratorService`, `SearchPapersRequest`.
- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3:** Move the files, add the shims, and update the imports.
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: everything passes, including `tests/test_mcp_orchestrator_logic.py` unchanged. Also run `$PY -c "import app.main"` to confirm it imports cleanly.
- [ ] **Step 5:** Commit: `refactor: group controller MCP client and orchestrator under app/mcp`

---

### Task 8: Evidence-review skill, eval fixtures and docs

**Files:**
- Create:
  - `skills/evidence-review/SKILL.md`
  - `skills/evidence-review/evals/cases.json`
  - `skills/evidence-review/evals/README.md`
- Modify: `docs/literature-agent.md`. Add an "MCP tool and skill" section and a module map of `app/literature/` and `app/mcp/`.
- Test: `tests/mcp/test_skill_assets.py`

`SKILL.md` content:
- **Frontmatter:** `name: evidence-review`, plus a `description` that is the trigger: "Use when you need published evidence for or against a scientific claim or hypothesis in POLARIS."
- **Body**, in under about 60 lines, with these sections:
  - **Tool sequence:** call `literature_get_evidence` once and pick the profile. There are no retrieval tools in this phase.
  - **Reading coverage:** one rule per status:
    - `strong`: synthesize and cite.
    - `weak`: report it as related context only, never as proof of the full claim.
    - `none`: say no local evidence was found.
    - `source_unavailable`: say the source couldn't be reached, and never say "no evidence exists".
  - **Reporting rules:**
    - Cite `[claim_id]` plus the DOI or paper_slug.
    - Keep author interpretation separate from directly reported evidence.
    - Surface `warnings`.
    - Never invent citations.
  - **Connecting:** how outside apps connect to `/mcp` with a session token, and that the token expires within hours.

`evals/cases.json` holds four cases: `strong`, `weak`, `none`, `source_unavailable`. Each has a fixture `EvidencePacket` JSON, a user question, `must_include` phrases and `must_not_include` phrases. For example, the `source_unavailable` case has `must_not_include: ["no evidence exists"]`. `evals/README.md` explains how to run the cases manually against an LLM in this phase.

- [ ] **Step 1: Write the failing test.**
  - `SKILL.md` exists, its frontmatter parses, and it has `name == "evidence-review"`.
  - It names the tool `literature_get_evidence` and all four status values.
  - Every eval case's packet validates as `EvidencePacket`, and the case statuses equal the set of four.
- [ ] **Step 2:** Run `$PY -m pytest tests/mcp/test_skill_assets.py -v`. Expected: FAIL.
- [ ] **Step 3:** Write the skill, the eval cases and the docs section.
- [ ] **Step 4:** Run `$PY -m pytest -q`. Expected: everything passes.
- [ ] **Step 5:** Commit: `docs: evidence-review skill, eval cases and MCP docs`
