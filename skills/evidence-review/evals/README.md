# Evidence-review eval cases

`cases.json` has one case per coverage status: `strong`, `weak`, `none` and `source_unavailable`. They check that an agent using [the skill](../SKILL.md) reports each status honestly. In this phase you run them by hand.

Each case has:

| Field | Use |
|---|---|
| `question` | What the user asks |
| `packet` | A fixture `EvidencePacket`, standing in for the tool result |
| `must_include` | Phrases the answer has to contain |
| `must_not_include` | Phrases the answer must not contain |

## Run a case

1. Start a fresh conversation with the LLM, with no MCP server connected, so the live tool cannot replace the fixture.
2. Give it the body of `SKILL.md` as instructions.
3. Send the `question`, followed by: "`literature_get_evidence` returned this result:" and the case's `packet` as JSON.
4. Check the answer. It passes if it contains every `must_include` phrase and no `must_not_include` phrase. Matching is a plain, case-insensitive substring check, so "this does not mean no evidence exists" still fails.
5. Read the answer too. Phrase checks do not catch invented citations: every claim ID, DOI and `paper_slug` in it must appear in the packet.

Answers vary between runs, so run each case a few times before drawing a conclusion.

`tests/mcp/test_skill_assets.py` checks that every packet still matches the schema. It does not call an LLM.
