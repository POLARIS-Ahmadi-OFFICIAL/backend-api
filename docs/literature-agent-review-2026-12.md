# Literature agent review, December 2026

The literature agent workflow went from **D+ to A** over three review rounds, across backend-api, web-frontend (including the Electron desktop app), mobile-development and shared-types. All work is on the `fix/literature-agent-workflow` branch in each repo.

How the system works now is documented in [literature-agent.md](./literature-agent.md). This file records what was found, what changed and what is still open.

## Grades

| Review | Overall grade |
|---|---|
| Start (before round 1) | D+ |
| After round 1 | B+ |
| After round 2 | B+ |
| After round 3 | A |

Round 1 fixed the bugs that broke the workflow. Round 2 added ownership, the shared contract, mobile parity and desktop data folders. Round 3 closed the gaps holding it below an A.

## Bugs fixed

### Critical

| Bug | Impact | Fix |
|---|---|---|
| Cancelling a job killed the API process | Job and API shared a process group, so `killpg` took the server down (it killed the test run too) | Jobs start in their own session and cancel never signals its own group |
| Finished jobs stayed "running" forever | Exited processes weren't reaped or settled, so zombies looked alive | Processes are reaped and settled on read; a missing exit code counts as failed |
| Section-boost patterns in the controller never matched | `\b` was written as a backspace in the embedded program, so methods, performance and stability sections were never boosted during extraction | Escapes corrected to `\\b` (one-line change). **Expect extraction results to change.** |
| `search_candidates` tool crashed on every call | It used `max_papers` and `mode`, which weren't defined there | Uses the run mode and the `max_candidates` argument |
| Windows liveness check could kill jobs | `os.kill(pid, 0)` terminates a process on Windows | Uses `OpenProcess`/`GetExitCodeProcess` |

### High

| Bug | Impact | Fix |
|---|---|---|
| Any user could see and cancel anyone's jobs | No job ownership | Jobs record `owner_id`; other users' jobs return 404; system jobs return 403 on cancel |
| Desktop app failed on read-only install folders | Paths inside the app bundle aren't writable | Unwritable folders move to a per-user data folder; original corpus stays searchable |
| Evidence packets blocked a request for up to 3 minutes | Clients timed out at 30 seconds, so builds looked like failures | Evidence packets are background jobs polled by the apps |
| No limit on job launches | One user could start unlimited extraction subprocesses | 3 active jobs per user, 429 with `Retry-After` past that |
| Mobile polling could stall forever | Polling only ran when app state was `active`, and it starts as `unknown` | Polling pauses only when the app is backgrounded (found by the new UI tests) |
| Orchestrator left abandoned retrieval jobs running | Timed-out jobs kept running | The orchestrator cancels the job when it gives up |

### Medium

- Job list read `.command.json` files as jobs and wasn't sorted or limited.
- Polling stopped while a job was `queued`, so queued jobs never updated in the apps.
- Search and request validation accepted blank queries and unbounded limits.
- Health reported only running jobs and hid config errors.
- Search re-read the whole corpus on every request (now cached by file modification time).
- The service was rebuilt on every request (now cached per config path).
- Web and mobile hand-copied the API types, with nothing checking them against the backend.
- Mobile had a duplicate `startLiteratureExtraction` and was missing cancel, profiles and evidence claims.

## What was added

- **Shared API contract.** All literature endpoints and models are in `shared-types/openapi/polaris-v1.yaml`. A backend test fails if the routes or models drift from it.
- **Generated app types.** Web and mobile copy the generated types with `npm run sync:api-types`. `npm run check:api-types` fails if they're out of date.
- **UI tests.** Vitest and Testing Library on web, jest-expo and React Native Testing Library on mobile: search, launch, cancel, system jobs, the cap error and the evidence flow.
- **Controller integrity tests.** Checks on the two programs embedded in the controller, which ordinary lint can't see.
- **CI.** All three app repos fetch shared-types (same branch name, else `main`) and fail if it's missing. Web and mobile CI run the type sync check, `tsc` and the UI tests.

## How it was checked

- Backend: 281 tests pass, 14 skipped.
- Web: `tsc`, ESLint and 5 UI tests pass; types in sync.
- Mobile: `tsc`, ESLint on the literature files and 5 UI tests pass; types in sync.
- shared-types: spec lints with 0 errors.
- Live run: the backend (with the real controller, auth disabled, a small test corpus) and the web app were run locally. Search returned results, and an evidence job started, was polled to completion and showed its packet. Every request succeeded.

## Still open

- **Mobile was not run on a device or simulator**, only in UI tests.
- **A full extraction was not run end to end.** It sends queries to Crossref and the LLM endpoint.
- **Mobile lint is scoped to the literature files** in CI. The rest of the app has 10 existing lint errors (phase mapper, history, auth, theme).
- **The controller still has dead copies of functions and about 40 silent `except: pass` blocks.** A robustness cleanup, not a known bug.
- **Merge order:** push the shared-types branch first, or the other repos' CI will fail fetching the spec.
- The old blocking `POST /literature/evidence_packet` still works and is marked deprecated. Remove it once nothing calls it.
