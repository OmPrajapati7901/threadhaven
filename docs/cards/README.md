# P0 cards

Twenty-four cards build the P0 prototype (`docs/plan.md` section 11): a question over a folder of
your documents streams an answer that cites files, runs survive a kill, and CI catches a stale
client. Write new cards from [TEMPLATE.md](TEMPLATE.md).

**Status:** `Ready` = can be handed out now. `Draft` = fully specified, but the Architect must write
and commit its locked tests first (and, for P0-13, finish spike S4). `Done` = merged. Every card is
complete; no card is a stub. A card's locked tests live on its `card/<ID>-<slug>` branch until the
card is implemented there, so `main` stays green.

## In dependency order

| Order | ID | Card | Tier | Role | Depends on | Estimate (h) | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | [P0-01](P0-01.md) | Scaffold the monorepo | M | Architect | — | 6–8 | Done |
| 2 | [P0-02](P0-02.md) | Finish the agent rules and record the first decisions | S | Architect | P0-01 | 2 | Done |
| 3 | [P0-23](P0-23.md) | Logging and telemetry wiring | M | Implementer | P0-01 | 2–3 | Done |
| 4 | [P0-03](P0-03.md) | Health contract and deterministic OpenAPI export | M | Implementer | P0-01 | 3–4 | Done |
| 5 | [P0-04](P0-04.md) | Generate the TypeScript client and fail on drift | S | Junior | P0-03 | 2–3 | Done |
| 6 | [P0-08](P0-08.md) | Run state machine | S | Junior | P0-03 | 1–2 | Done |
| 7 | [P0-05](P0-05.md) | Database models and Alembic baseline | M | Implementer | P0-03, P0-08 | 4–6 | Done |
| 8 | [P0-06](P0-06.md) | Workspace-scoped sessions and the API database dependency | M | Implementer | P0-05 | 4–5 | Done |
| 9 | [P0-07](P0-07.md) | Single-user setup, login and sessions | M | Implementer | P0-06 | 5–7 | Done |
| 10 | [P0-09](P0-09.md) | Model I/O contracts, adapter protocol and shared adapter tests | L | Architect | P0-03 | 4–6 | Done |
| 11 | [P0-10](P0-10.md) | Scripted fake model adapter | S | Junior | P0-09 | 2–3 | Done |
| 12 | [P0-11](P0-11.md) | OpenAI-compatible adapter (OmniRoute and Ollama) | M | Implementer | P0-09, P0-10 | 6–8 | Done |
| 13 | [P0-12](P0-12.md) | Run store: state, steps and the event log | M | Implementer | P0-06, P0-08 | 6–7 | Done |
| 14 | [P0-16](P0-16.md) | Tool registry, effect classes and `workspace.read_file` | M | Implementer | P0-09 | 5–6 | Done |
| 15 | [P0-17](P0-17.md) | `kb.search` keyword tool over a folder | S | Junior | P0-16 | 3 | Done |
| 16 | [P0-13](P0-13.md) | Run supervisor: leases, heartbeats and resume | L | Architect | P0-12, spike S4 | 8–10 | Done |
| 17 | [P0-14](P0-14.md) | Run event stream (SSE) with replay | M | Implementer | P0-07, P0-12 | 6–8 | Done |
| 18 | [P0-15](P0-15.md) | Run events in OpenAPI and the TypeScript client | M | Implementer | P0-04, P0-14 | 3–4 | Done |
| 19 | [P0-24](P0-24.md) | Conversations and runs API | M | Implementer | P0-07, P0-12, P0-13 | 4–6 | Done |
| 20 | [P0-18](P0-18.md) | Agent loop v0 | L | Architect | P0-11, P0-13, P0-16, P0-17, P0-24 | 11–15 | Done |
| 21 | [P0-21](P0-21.md) | Usage ledger and run budgets | M | Implementer | P0-18 | 5–6 | Done |
| 22 | [P0-19](P0-19.md) | Web shell: UI package, routing, setup, login and list | M | Implementer | P0-04, P0-07, P0-24 | 6–8 | Done |
| 23 | [P0-20](P0-20.md) | Chat view with a live run timeline | M | Implementer | P0-15, P0-18, P0-19, P0-24 | 8–10 | Done |
| 24 | [P0-22](P0-22.md) | Kill -9 recovery harness | L | Architect | P0-13, P0-18 | 5–6 | Done |

**Total:** 111–146 hours of cards, plus about 48 hours of spikes (S1–S6 in
[docs/spikes/](../spikes/README.md)), so P0 is about 159–194 hours, roughly 30 hours more than the
plan's first estimate of 120–160 hours. Your logged hours per card (in [LOG.md](LOG.md)) replace
these estimates after three weeks.

**Critical path:** P0-01 → P0-03 → P0-08 → P0-05 → P0-06 → P0-12 → spike S4 → P0-13 → P0-24 →
P0-18 → P0-20.

**By role:** Architect (Claude Code) 6 cards, Implementer (Codex) 14, Junior (OpenCode free model)
4. Junior cards are the pilot for picking a free model: start with P0-08 and P0-10.

## P1 migration cards (ADR-0005)

Move the runtime onto LangGraph, LangChain chat models and Langfuse tracing before M1
(owner decision, 2026-11-07). The Architect replaces the locked tests each card names, in a commit
of its own before hand-off; every old assertion keeps a counterpart. P1-00 to P1-04 are done
(P1-03 in PR #40, P1-04 in PR #41); P1-05 (owner, 2026-11-09: secrets from `.env`, no Keychain)
is in progress; M1 is next.

| Order | ID | Card | Tier | Role | Depends on | Estimate (h) | Status |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | [P1-00](P1-00.md) | Record the LangGraph and LangChain decision | S | Architect | P0 | 3–4 | Done |
| 2 | [P1-01](P1-01.md) | LangChain chat-model layer in providers | M | Implementer | P1-00 | 8–10 | Done |
| 3 | [P1-02](P1-02.md) | Agent loop on LangGraph and LangChain chat models | L | Architect | P1-01 | 12–16 | Done |
| 4 | [P1-03](P1-03.md) | LangGraph's checkpointer owns resume | L | Architect | P1-02 | 10–14 | Done |
| 5 | [P1-04](P1-04.md) | Tracing to Langfuse | M | Implementer | P1-02, P1-03 | 3–4 | Done |
| 6 | [P1-05](P1-05.md) | Read every secret from `.env`; remove the Keychain (ADR-0006) | S | Architect | P1-04 | 1–2 | In progress |

**Total:** 36–48 hours. P1-04 is stacked on P1-03 (owner, 2026-11-08: the session id touches files P1-03 rewrites). M1 starts after P1-03.

## Tooling cards

Cards that change how the coding agents are configured, not the product. Not counted in the P0
total above.

| ID | Card | Tier | Role | Depends on | Estimate (h) | Status |
| --- | --- | --- | --- | --- | --- | --- |
| [P0-25](P0-25.md) | Define each reviewer agent once and generate the per-tool copies | M | Implementer | P0-02 | 3–4 | Done |
| [P0-26](P0-26.md) | Align the P0 cards with the extensibility review | L | Architect | P0-25 | 3–4 | Done |

## Files beside the cards

- [TEMPLATE.md](TEMPLATE.md): how to write a card, with the definition of ready.
- [LOG.md](LOG.md): one row per attempt (card, tool, model, hours, result).
- [PR_TEMPLATE.md](PR_TEMPLATE.md): what every pull request description contains.
- `<ID>.QUESTIONS.md`: written by an agent that is stuck; the Architect answers in the card.
