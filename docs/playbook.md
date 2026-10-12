> Exported from the Claude Doc "Implementation playbook" (https://claude.ai/code/artifact/48389c57-29c8-4279-9b9d-3e82260ef3b0), revision 4, on 2026-10-11.
> The doc is where you read and comment; this file is what coding agents read.
> After changing the doc, re-export (ask Claude Code) so the two stay in sync.

# Implementation playbook

The strongest model writes interfaces, tests and task cards; cheaper agents implement one small card at a time; CI and a review pass decide. This is how Codex and free models in OpenCode can build most of Threadhaven without making design decisions.

## 1. Roles

| Role | Tool and model | Does | Never does |
| --- | --- | --- | --- |
| Architect | Claude Code on your Claude plan, strongest model it offers | ADRs, interfaces (Protocols, Pydantic contracts), task cards, locked tests, every review, cards that failed twice | Bulk implementation (it spends the scarcest allowance) |
| Implementer | Codex on your ChatGPT plan | Tier M cards; extra tests for new branches | Change contracts, interfaces or locked tests |
| Junior | OpenCode with one of its built-in free models (used inside OpenCode), or a local model | Tier S cards: boilerplate, routers from a spec, UI from generated types, fixtures, docs | Touch `core/policy`, `core/runs`, the journal, auth, sandbox or anything security-related |
| You | — | Merge, run the affected path in the app, label eval results, decide | — |

OmniRoute ships a setup command for OpenCode (`omniroute configure opencode`, per its [README](https://github.com/diegosouzapw/OmniRoute/blob/7f3cbb046b/README.md)). Pick the Junior's model by measurement: give the same two S cards to two free models and keep the one that passes with fewer attempts.

**Which free models, and what they see.** OpenCode's [Zen page](https://opencode.ai/docs/zen/) (updated 2026-10-11) lists 13 free models with different data terms:

| Data terms on the page | Free models |
| --- | --- |
| Provider has zero retention and does not train on your data | Space Bunny Free, LongCat 2.5 Preview Free, Step 5 Preview Free |
| "During its free period, collected data may be used to improve the model" | Big Pickle, Exo Free, MiMo-V2.6-Flash Free, MiMo-V2.5 Free, Ling 3.1 Flash Free, Ling 3.0 Flash Fin Free |
| "Trial use only — do not submit personal or confidential data" (NVIDIA endpoints) | Nemotron 3 Ultra Free, Nemotron 3.5 Lightning Free |
| Prompts used to train future models in exchange for a discount | Muse Spark 1.3 Contributor Free |
| Not used for training; free-tier retention not stated | Jev 1.13 Free |

Threadhaven's source code is not the private data your boundary protects, so any of them may take S cards. Still: run the two-card pilot on the zero-retention three first, never put secrets or personal documents in a card, and keep test fixtures synthetic. Every free model is offered "for a limited time", so re-run the pilot when one disappears.

**Your OpenCode list (2026-10-11)** shows 11 of these. MiMo-V2.5 Free and Jev 1.13 Free are not in it. "Muse Spark 1.3 Free" is most likely the page's Muse Spark 1.3 Contributor Free; check its model info in OpenCode before use. Pilot order for the Junior role:

1. **First pilot:** Space Bunny Free, LongCat 2.5 Preview Free, Step 5 Preview Free (zero retention). Give the first two to the same two S cards (P0-08, P0-10); keep the winner; use the third as a backup.
2. **Fallbacks if those disappear or fail:** Big Pickle, Exo Free, MiMo-V2.6-Flash Free, Ling 3.1 Flash Free, Ling 3.0 Flash Fin Free. Your code may be used to improve these models during their free period.
3. **Only for code you would publish anyway:** Nemotron 3 Ultra Free and Nemotron 3.5 Lightning Free (logged by NVIDIA; trial use).
4. **Skip:** Muse Spark 1.3 Free, if it is the Contributor variant, because your prompts would train future models.

The page gives no quality figures, so the pilot decides. Record each attempt in `docs/cards/LOG.md` (model, card, attempts, review result).

## 2. Repository rules every agent reads

Codex and OpenCode read `AGENTS.md`; Claude Code reads `CLAUDE.md`, which imports it with `@AGENTS.md`. Draft for card P0-02:

```markdown
# AGENTS.md — Threadhaven

Threadhaven is a single-user, local-first agent workspace. Python (FastAPI) owns ALL agent
behaviour; TypeScript clients only render state and send input. Read the task card first.

## Commands
- `just check`   lint + typecheck + tests for changed packages (must be green before you stop)
- `just gen`     regenerate schemas/openapi.json and the TS client (run after any contract change)
- `just test <package>`   run one package's tests
- `just dev`     run the app locally

## Layers (enforced by import-linter; a violation fails CI)
contracts <- db <- core <- apps/api ; providers, tools, sandbox, retrieval depend only on
contracts and on interfaces in core. Packages never import apps. TS apps import only
@threadhaven/api-client and @threadhaven/ui. No LLM SDK in any TypeScript package.

## Rules
- Change only the files your card lists under "Create/modify". Nothing else.
- Never edit, skip, weaken or delete a test under `tests/locked/`. If one seems wrong, stop.
- No new dependencies unless the card names them.
- Python 3.13+, full type hints, pyright strict in contracts/core/db. Pydantic v2.
- Files <= 300 lines, functions <= 50 lines. Logging via structlog; never print; never log secrets.
- Async for I/O. No module-level mutable state except settings.
- UI: add components with the shadcn CLI into packages/ts/ui; no other UI kit, no hand-rolled primitives.
- No agent or LLM frameworks (LangChain, LangGraph, LiteLLM) unless an ADR approves one.
- Run state changes only through `check_transition()`; tool calls only through `policy.decide()`.

## When stuck
If anything is ambiguous or a locked test looks wrong, write `docs/cards/<ID>.QUESTIONS.md`
with the exact question and stop. Do not guess. Two failed `just check` runs after your own
fixes = stop and report the output.

## Finish
Branch `card/<ID>-<slug>`, conventional commits, PR description from
`docs/cards/PR_TEMPLATE.md` (what changed, files, test output, open questions).
```

## 3. Task card template

Cards live in `docs/cards/<ID>.md`. Card writing is an Architect task, done one milestone ahead of implementation.

```markdown
# <ID> — <title>
Tier: S | M | L        Role: Junior | Implementer | Architect        Depends on: <IDs>

## Goal
One sentence describing the observable result.

## Read first (max 5 files)
- path/one.py

## Create / modify (exact paths; nothing else)
- path/new_file.py (create)

## Do not touch
- everything else; especially tests/locked/

## Interfaces (copy exactly)
<signatures, models, enums>

## Steps
1. ...

## Tests that must pass
`just test <package>` including tests/locked/<file>.py

## Acceptance checks
- observable checks beyond tests

## Out of scope
- ...

## Size limit
S: <= 3 files, <= 300 changed lines. M: <= 6 files, <= 600 lines.

## Escalation
Two failed attempts -> next tier, with the failing output attached.
```

## 4. Sizing, escalation and review

- **S (Junior):** mechanical, inside one package, interfaces and locked tests provided.
- **M (Implementer):** up to six files, judgement inside given interfaces.
- **L (Architect):** design or security relevant: policy, approvals, journal and supervisor, SSE replay, sandbox driver, citation verifier, auth. The Architect either writes it or splits it into S and M cards plus locked tests.
- **Escalation:** two red `just check` runs after the agent's own fix attempts → one tier up, with the output.
- **Review checklist (Architect, on `git diff main`):** only listed files changed; no test weakened or skipped; no new dependency; layer rules hold; error paths tested; names match the card; no secrets in logs.

## 5. The loop for every card

1. Architect writes the card and its locked tests (red).
2. Implementer or Junior makes them green and runs `just check`.
3. CI runs contracts drift, import-linter and tests (run `just check` locally as the gate if CI minutes are a concern).
4. Architect reviews the diff against the checklist.
5. You run the affected path and merge.
6. Log card ID, role, model, attempts, hours and review result in `docs/cards/LOG.md`; after three weeks this gives your real calendar rate.

**Starting prompts.** Codex or OpenCode: *"Read AGENTS.md and docs/cards/P0-08.md. Implement only what the card says. Run `just check`. If anything is unclear, write docs/cards/P0-08.QUESTIONS.md and stop."* Claude Code review: *"Review `git diff main` for card P0-08 against the review checklist in AGENTS.md; list violations with file:line; do not edit."*

## 6. P0 cards

The first ten backlog tasks (T1–T10) split into 22 cards. Four are written out in full below as the model for the rest.

| ID | Card | Tier | Role | Depends on | Main paths | Done when |
| --- | --- | --- | --- | --- | --- | --- |
| P0-01 | Monorepo scaffold | M | Architect | — | root config, `apps/api`, `apps/web`, `packages/*` stubs, CI | `just dev` serves `/api/v1/health` and a Vite page; `just check` green |
| P0-02 | Agent rules and card system | S | Architect | P0-01 | `AGENTS.md`, `CLAUDE.md`, `docs/cards/`, `docs/adr/` | Files committed; one dry-run card executed by OpenCode |
| P0-03 | Contracts and OpenAPI export | M | Implementer | P0-01 | `packages/py/contracts`, `apps/api` | Card below |
| P0-04 | TS client generation and drift CI | S | Junior | P0-03 | `packages/ts/api-client`, CI job | Stale-client PR fails CI |
| P0-05 | Database models and Alembic baseline | M | Implementer | P0-03 | `packages/py/db` | Card below |
| P0-06 | Repository layer with workspace scoping | M | Implementer | P0-05 | `threadhaven_db/repositories/` | Unscoped query test fails as designed |
| P0-07 | Single-user auth | M | Implementer, Architect review | P0-06 | `apps/api/.../auth/` | 401 without session; lockout after 10 failures |
| P0-08 | Run state machine | S | Junior | P0-03 | `threadhaven_core/runs/states.py` | Card below |
| P0-09 | ModelAdapter protocol and ModelEvent contracts | L | Architect | P0-03 | `packages/py/providers/.../base.py`, contracts | Interfaces merged; locked contract tests written |
| P0-10 | Scripted fake adapter | S | Junior | P0-09 | `providers/.../fake.py` | Card below |
| P0-11 | OpenAI-compatible adapter | M | Implementer | P0-09 | `providers/.../openai_compat.py` | Shared contract tests pass on recorded fixtures; live test passes against OmniRoute and LM Studio |
| P0-12 | Run persistence: `transition_run()` writes state + event in one transaction | M | Implementer | P0-06, P0-08 | `threadhaven_core/runs/store.py` | Invalid transition rolls back; event `seq` gapless |
| P0-13 | Supervisor: leases, heartbeat, resume | L | Architect | P0-12 | `threadhaven_core/runs/supervisor.py` | Expired lease re-acquired; resume from last checkpoint |
| P0-14 | SSE endpoint with replay and coalescing | M | Implementer, locked tests by Architect | P0-12 | `apps/api/.../streaming/` | Reconnect test: no gaps, no duplicates |
| P0-15 | `RunEvent` union in OpenAPI and TS | M | Implementer | P0-14, P0-04 | `openapi.py`, api-client | TS discriminated union type-checks |
| P0-16 | Tool registry, effect classes, `workspace.read_file` | M | Implementer, locked security tests | P0-09 | `packages/py/tools` | Path traversal and symlink-escape tests pass |
| P0-17 | `kb.search` keyword tool over a sample folder (FTS5) | S | Junior | P0-16 | `tools/.../kb_search.py` | Returns ranked snippets with file names |
| P0-18 | Agent loop v0 | L | Architect | P0-11, P0-13, P0-16 | `threadhaven_core/loop/` | Scripted test passes; live question cites files |
| P0-19 | Web login and conversation list | S | Junior | P0-07, P0-04 | `apps/web/src/routes/` | Playwright login test passes |
| P0-20 | Chat view with live timeline | M | Implementer | P0-15, P0-19 | `apps/web/src/features/run/` | Refresh mid-run restores timeline |
| P0-21 | Usage ledger and budget caps | M | Implementer | P0-11, P0-12 | `threadhaven_core/budget/` | $0.05 cap stops a scripted run |
| P0-22 | Kill -9 recovery harness | L | Architect | P0-13 | `packages/py/evals/recovery/` | 10/10 fake runs resume |

Spikes S1–S6 (section 11 of the main plan) are yours with the Architect, interleaved after P0-11.

**Added card P0-23 — Logging and telemetry wiring** (S · Junior · depends on P0-01). Configure `structlog` JSON output to `.data/logs/` with `run_id`, `step_id` and `trace_id` fields; set up the OpenTelemetry tracer and OTLP exporter only when `THREADHAVEN_OTLP_ENDPOINT` is set; add `just obs` to start the Aspire Dashboard container. Done when one request to `/api/v1/health` appears as a trace in the dashboard and as a log line carrying the same `trace_id`.

### P0-03 — Contracts and OpenAPI export

Tier M · Implementer · Depends on P0-01

- **Goal:** `GET /api/v1/health` exists, is described by a Pydantic contract, and the OpenAPI document exports deterministically.
- **Create/modify:** `packages/py/contracts/src/threadhaven_contracts/{__init__,common,health}.py`; `apps/api/src/threadhaven_api/{main,openapi}.py`.
- **Locked tests:** `apps/api/tests/locked/test_openapi.py` asserts the path `/api/v1/health` exists, `components.schemas` contains `HealthResponse`, the operation id is `getHealth`, and two exports are byte-identical.
- **Done when:** `uv run python -m threadhaven_api.openapi > schemas/openapi.json` produces the same file twice; `just check` green.
- **Out of scope:** auth, database, any other route.

```python
# threadhaven_contracts/common.py
from pydantic import BaseModel, ConfigDict

class Contract(BaseModel):
    """Base for every public API model: no unknown fields, immutable."""
    model_config = ConfigDict(extra="forbid", frozen=True)

# threadhaven_contracts/health.py
from typing import Literal
from .common import Contract

class HealthResponse(Contract):
    status: Literal["ok"]
    version: str

# threadhaven_api/main.py
def create_app() -> FastAPI: ...
# registers GET /api/v1/health with response_model=HealthResponse, operation_id="getHealth"

# threadhaven_api/openapi.py
def export_openapi() -> dict[str, Any]: ...
# __main__: print(json.dumps(export_openapi(), indent=2, sort_keys=True))
```

### P0-05 — Database models and Alembic baseline

Tier M · Implementer · Depends on P0-03

- **Goal:** a fresh SQLite file migrates to the baseline schema for Workspace, User, AuthSession, Conversation, Message, Run, Step and RunEvent, with the pragmas set on every connection.
- **Create/modify:** `packages/py/db/src/threadhaven_db/{base,ids,models,engine}.py`, `packages/py/db/migrations/env.py`, `packages/py/db/migrations/versions/0001_baseline.py`, `packages/py/db/alembic.ini`.
- **Rules:** `new_id()` in `ids.py` returns a UUIDv7 (stdlib on Python 3.14, else the package chosen in P0-01); every owned table has an indexed `workspace_id`; timestamps are timezone-aware UTC; Alembic `render_as_batch=True`; foreign keys: deleting a conversation cascades to its messages and runs, deleting a run cascades to steps and events, deleting a workspace is restricted.
- **Constraints:** `UNIQUE(conversation_id, seq)` on messages, `UNIQUE(run_id, idx)` on steps, `UNIQUE(run_id, seq)` on run events.
- **Engine:** `create_engine(url: str) -> AsyncEngine` using `aiosqlite`, with a `connect` listener on `engine.sync_engine` that runs `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`.
- **Locked tests:** `packages/py/db/tests/locked/test_baseline.py`: upgrade to head on a temp file; all eight tables exist; `PRAGMA foreign_keys` returns 1 and `journal_mode` returns `wal`; a duplicate `(run_id, seq)` raises `IntegrityError`; deleting a conversation removes its messages.
- **Out of scope:** repositories, auth logic, any other table.

### P0-08 — Run state machine

Tier S · Junior · Depends on P0-03

- **Goal:** one pure function decides whether a run may move from one state to another.
- **Create/modify:** `packages/py/contracts/src/threadhaven_contracts/runs.py` (enum only) and `packages/py/core/src/threadhaven_core/runs/states.py`.
- **Locked tests:** `packages/py/core/tests/locked/test_states.py`, parametrized over all 100 state pairs: a pair is allowed exactly when it is in `ALLOWED`; terminal states have no outgoing transitions; every non-terminal state can reach `cancelled`; the error message names both states.
- **Done when:** `just test core` green; no other file changed.

```python
# threadhaven_contracts/runs.py
from enum import StrEnum

class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    PAUSED = "paused"
    NEEDS_ATTENTION = "needs_attention"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"
    FAILED = "failed"
    CANCELLED = "cancelled"

# threadhaven_core/runs/states.py
from threadhaven_contracts.runs import RunState as S

TERMINAL: frozenset[S] = frozenset({S.COMPLETED, S.COMPLETED_WITH_WARNINGS, S.FAILED, S.CANCELLED})

ALLOWED: dict[S, frozenset[S]] = {
    S.QUEUED: frozenset({S.RUNNING, S.CANCELLED}),
    S.RUNNING: frozenset({S.WAITING_APPROVAL, S.PAUSED, S.NEEDS_ATTENTION, S.COMPLETED,
                          S.COMPLETED_WITH_WARNINGS, S.FAILED, S.CANCELLING}),
    S.WAITING_APPROVAL: frozenset({S.RUNNING, S.PAUSED, S.CANCELLING}),
    S.PAUSED: frozenset({S.RUNNING, S.CANCELLING}),
    S.NEEDS_ATTENTION: frozenset({S.RUNNING, S.CANCELLING}),
    S.CANCELLING: frozenset({S.CANCELLED}),
    # terminal states map to an empty set
}

class InvalidTransition(Exception):
    """Raised when a run would move between states not linked in ALLOWED."""

def check_transition(current: S, target: S) -> None:
    """Return None if allowed; otherwise raise InvalidTransition naming both states."""
```

### P0-10 — Scripted fake adapter

Tier S · Junior · Depends on P0-09

- **Goal:** a model adapter that replays scripted turns, so every runtime path can be tested without a model or money.
- **Create/modify:** `packages/py/providers/src/threadhaven_providers/fake.py` only.
- **Behaviour:** each call to `stream()` consumes the next scripted turn and yields its events in order; an optional per-event delay simulates streaming; a `ProviderError` event in the script is yielded and ends the turn; every received `ModelRequest` is appended to `requests` for assertions; when `cancel` is set, the stream stops before the next event; running out of turns raises `ScriptExhausted`.
- **Locked tests:** `packages/py/providers/tests/locked/test_fake.py` plus the shared adapter contract suite from P0-09.

```python
# interfaces from P0-09 (do not change)
class ModelAdapter(Protocol):
    def stream(self, request: ModelRequest, *, cancel: asyncio.Event | None = None
               ) -> AsyncIterator[ModelEvent]: ...

# fake.py
class ScriptExhausted(Exception): ...

class ScriptedAdapter:
    requests: list[ModelRequest]
    def __init__(self, turns: list[list[ModelEvent]], *, delay_s: float = 0.0) -> None: ...
    async def stream(self, request: ModelRequest, *, cancel: asyncio.Event | None = None
                     ) -> AsyncIterator[ModelEvent]: ...   # async generator
```

## 7. Writing the next cards

At the end of each milestone, ask Claude Code: *"Using docs/cards/TEMPLATE.md, the main plan's sections for milestone M1, and the merged code, write cards for M1 at tiers S/M/L with locked tests for every L and M card. Keep each card within its size limit."* Review the card list before any implementation starts.
