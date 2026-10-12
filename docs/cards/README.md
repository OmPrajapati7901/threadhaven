# P0 cards

Status `ready` = can be handed out; `stub` = the Architect finishes it first (see `TEMPLATE.md`).

| ID | Card | Tier | Role | Depends on | Status |
| --- | --- | --- | --- | --- | --- |
| [P0-01](P0-01.md) | Monorepo scaffold | M | Architect | — | stub |
| [P0-02](P0-02.md) | Agent rules and card system | S | Architect | P0-01 | stub |
| [P0-03](P0-03.md) | Contracts and OpenAPI export | M | Implementer | P0-01 | ready |
| [P0-04](P0-04.md) | TS client generation and drift CI | S | Junior | P0-03 | stub |
| [P0-05](P0-05.md) | Database models and Alembic baseline | M | Implementer | P0-03 | ready |
| [P0-06](P0-06.md) | Repository layer with workspace scoping | M | Implementer | P0-05 | stub |
| [P0-07](P0-07.md) | Single-user auth | M | Implementer, Architect review | P0-06 | stub |
| [P0-08](P0-08.md) | Run state machine | S | Junior | P0-03 | ready |
| [P0-09](P0-09.md) | ModelAdapter protocol and ModelEvent contracts | L | Architect | P0-03 | stub |
| [P0-10](P0-10.md) | Scripted fake adapter | S | Junior | P0-09 | ready |
| [P0-11](P0-11.md) | OpenAI-compatible adapter | M | Implementer | P0-09 | stub |
| [P0-12](P0-12.md) | Run persistence: `transition_run()` writes state + event in one transaction | M | Implementer | P0-06, P0-08 | stub |
| [P0-13](P0-13.md) | Supervisor: leases, heartbeat, resume | L | Architect | P0-12 | stub |
| [P0-14](P0-14.md) | SSE endpoint with replay and coalescing | M | Implementer, locked tests by Architect | P0-12 | stub |
| [P0-15](P0-15.md) | `RunEvent` union in OpenAPI and TS | M | Implementer | P0-14, P0-04 | stub |
| [P0-16](P0-16.md) | Tool registry, effect classes, `workspace.read_file` | M | Implementer, locked security tests | P0-09 | stub |
| [P0-17](P0-17.md) | `kb.search` keyword tool over a sample folder (FTS5) | S | Junior | P0-16 | stub |
| [P0-18](P0-18.md) | Agent loop v0 | L | Architect | P0-11, P0-13, P0-16 | stub |
| [P0-19](P0-19.md) | Web login and conversation list | S | Junior | P0-07, P0-04 | stub |
| [P0-20](P0-20.md) | Chat view with live timeline | M | Implementer | P0-15, P0-19 | stub |
| [P0-21](P0-21.md) | Usage ledger and budget caps | M | Implementer | P0-11, P0-12 | stub |
| [P0-22](P0-22.md) | Kill -9 recovery harness | L | Architect | P0-13 | stub |
| [P0-23](P0-23.md) | Logging and telemetry wiring | S | Junior | P0-01 | stub |

Spikes S1–S6 are in `docs/plan.md`, section 11. P0-02 is partly done: `AGENTS.md`, `CLAUDE.md` and the agent setup already exist.
