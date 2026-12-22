---
name: evidence-review
description: Use when you need published evidence for or against a scientific claim or hypothesis in POLARIS.
---

# Evidence review

Check a claim against the POLARIS literature corpus and report only what the corpus supports.

## Tool sequence

1. Call `literature_get_evidence` once, with `query` set to the claim, naming its materials, conditions and outcome.
2. Pick `profile_id`:
   - `hypothesis_support` (default): 5 papers.
   - `hypothesis_support_wide`: 10 papers, for a broader look.
3. Read `coverage.status`, `claims` and `warnings` before writing anything.

There are no retrieval tools in this phase. You cannot add papers or start extraction, so do not promise to.

## Reading coverage

- `strong`: synthesize the claims and cite them. Check that each one actually addresses the question, including its direction (for or against).
- `weak`: report it as "related context only", never as proof of the full claim.
- `none`: say that "no local evidence was found". This covers the local corpus only, not all published work.
- `source_unavailable`: say the literature source "could not be reached" and give the warning. Never say "no evidence exists", not even negated: nothing was searched.

## Reporting rules

- Cite each statement as `[claim_id]` plus the DOI, or the `paper_slug` when there is no DOI. Example form: `[E2] (paper_slug)`.
- If a packet has papers or relationships but no claims, cite the `paper_slug` or `paper_id` and say there is no claim ID.
- Keep author interpretation (`evidence_type` containing `author_interpretation`) separate from directly reported evidence.
- A claim with `query_relevance` of `partial_context_only` supports only part of the question.
- Include each claim's `limitations`.
- Surface every entry in `warnings` to the reader.
- Never invent citations, claim IDs, DOIs or findings. Use only what the packet contains.

## Connecting

Outside apps connect to the POLARIS MCP server over streamable HTTP at `/mcp/` (keep the trailing slash), with `Authorization: Bearer <session token>`. The token is a Supabase session JWT and expires within hours, so get a new one when calls return 401. Setup details are in `docs/literature-agent.md`, "MCP tool and skill".
