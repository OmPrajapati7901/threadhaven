# AGENTS.md — Threadhaven

Threadhaven is a single-user, local-first agent workspace. Python (FastAPI) owns ALL agent
behaviour; TypeScript clients only render state and send input. Read your task card first
(`docs/cards/<ID>.md`; index in `docs/cards/README.md`). The full plan is `docs/plan.md` and the
build process is `docs/playbook.md`.

## Commands
- `just check`   whole repo: lint, format check, typecheck, import layers, size limits, tests and
  the card log row (must be green before you stop)
- `just gen`     regenerate schemas/openapi.json and the TS client (run after any contract change;
  a placeholder until P0-04)
- `just test <package>`   run one package's tests: contracts, core, db, providers, tools, evals,
  api or web
- `just fmt`     format Python and TypeScript sources in place
- `just sync-agents`   regenerate the per-tool reviewer agents from `.agents/agents/`
- `just dev`     run the app locally (API on :8000, web on :5173 proxying /api)

## Layers (enforced by import-linter for every package that exists; a violation fails CI)
contracts <- db <- core <- apps/api ; providers, tools, sandbox, retrieval depend only on
contracts and on `threadhaven_core.interfaces` (protocols, tool definition types, the
untrusted-content wrapper); they never read settings, the composition root in apps/api passes
values in. Packages never import apps. Vendor libraries stay behind their adapter: `openai`,
`anthropic`, `langchain_openai` and `langchain_anthropic` only in providers; `langgraph` only in
core; `langfuse` only in apps/api; `langsmith` nowhere (langchain-core pulls it in, we never
import it); FastAPI only in apps/api; SQLAlchemy never in contracts, providers or tools; `langchain_core` and `langgraph` never in contracts, db or tools
(ADR-0005). TS apps import only @threadhaven/api-client and @threadhaven/ui. No LLM or MCP SDK in
any TypeScript package (`scripts/check_ts_deps.py`).

## Rules
- Change only the files your card lists under "Create/modify". Nothing else, except your row in
  `docs/cards/LOG.md` and a `docs/cards/<ID>.QUESTIONS.md`.
- Never edit, skip, weaken or delete a test under `tests/locked/`. If one seems wrong, stop.
- Never edit existing lint/format configs to make checks pass (a hook blocks it in Claude Code and OpenCode).
- No new dependencies unless the card names them. No agent or LLM frameworks unless an ADR
  approves one: ADR-0005 approves `langgraph`, `langgraph-checkpoint-sqlite`, `langchain-core`,
  `langchain-openai`, `langchain-anthropic` and `langfuse`; the umbrella `langchain` package and
  LiteLLM stay banned. No prebuilt agents (`langgraph.prebuilt`, `create_agent`,
  `create_react_agent`, `ToolNode`): they bypass `policy.decide()`.
- Python 3.14 (ADR-0003; UUIDv7 via stdlib `uuid.uuid7()`), full type hints, `X | None`, pyright strict in contracts/core/db/providers/tools, ruff for lint + format. Pydantic v2 for every boundary model.
- Files <= 300 lines, functions <= 50 lines (`just check` measures files and Python functions;
  reviewers check TypeScript functions). Logging via structlog; never print; never log secrets.
- No coverage percentage gate: the card's locked tests pass and every new branch and error path
  has its own test.
- Async for I/O. No module-level mutable state except settings.
- Run state changes only through `check_transition()`; tool calls only through `policy.decide()`
  (an unknown tool name never reaches a tool: the registry answers it directly).
- UI: add components with the shadcn CLI into packages/ts/ui; no other UI kit, no hand-rolled primitives.
- Secrets come from the git-ignored `.env` for now (ADR-0006; no Keychain): `SecretStr` settings
  such as `THREADHAVEN_MODEL_API_KEY` and `THREADHAVEN_LANGFUSE_{PUBLIC,SECRET}_KEY`, unwrapped
  only in the composition root, never in prompts, logs, events or errors. Only the app's entry
  point loads `.env`; code never reads `.env`, `os.environ` or `LANGFUSE_*` (or `LANGSMITH_*`)
  variables itself, the composition root passes the client in.

## Design invariants (every card and every review)
- Enforcement is a direct call that fails closed (policy, budgets, workspace scoping). Observers
  (event bus, logs, traces) subscribe and must never break a run; no mandatory step goes through
  events.
- Stored shapes carry a version `v` (events, checkpoints, message content). Within a version,
  fields are only added, with defaults; never removed or renamed.
- A unit of work that writes opens with `begin_write` or `scoped_session(..., write=True)`
  (`BEGIN IMMEDIATE`); reads use the default. Sessions stay short: commit or close before awaiting
  anything other than the database (a model call, a streamed response), and never hold a write
  transaction while calling code that opens its own (`RunStore`, the supervisor): it waits on
  itself until `busy_timeout` and fails.
- A tool never crashes a run: the registry returns `ok=False` for an unknown tool, bad arguments,
  a timeout or a handler error. Tool descriptions never name another tool.
- A LangGraph node re-runs from its top when a run resumes. A node does one unit of work (one model
  call, one tool call); a side effect never shares a node with `interrupt()`; LangGraph's
  `RetryPolicy` is not used (it sleeps on the real clock). Clients read `run_events`, never
  LangGraph stream modes.
- Code that sleeps, polls or measures elapsed time takes its clock and sleep as parameters; tests
  drive a fake clock instead of waiting on real time (`asyncio.timeout` around a call is fine).
- Inside a run every log line carries `run_id` (and `step_id` inside a step), with one line per
  model call and per tool call.
- Add an abstraction only once its trigger in `docs/guides/README.md` (or the guide's section 6)
  has appeared.

## Standards to read before editing (path-scoped; files carry "Threadhaven overrides" that win)
- Design: `docs/guides/extensible-software.md`, only the sections your card cites;
  `docs/guides/README.md` lists the patterns still waiting for their trigger
- Any file: `.claude/rules/common/{coding-style,code-review,testing,security,git-workflow}.md`
- Python: `.claude/rules/python/{coding-style,testing,security}.md`; FastAPI code also `python/fastapi.md`
- TypeScript: `.claude/rules/typescript/coding-style.md`; React also `.claude/rules/react/*.md`

## Skills (`.agents/skills/`, read by Codex, OpenCode and, via symlink, Claude Code)
Load the one that matches the task: `contract-first`, `fastapi-patterns`, `python-patterns`,
`python-testing`, `api-design`, `error-handling`, `verification-loop`, `eval-harness`,
`e2e-testing`, `agent-harness-construction`, `agent-security-hardening`, `prompt-caching-strategy`,
`regex-vs-llm-structured-text`, `react-patterns`, `react-testing`, `frontend-a11y`,
`vite-patterns`, `architecture-decision-records`.

## Reviewers
Each reviewer is defined once in `.agents/agents/<name>.md`; `just sync-agents` writes the copies
in `.claude/agents/` (Claude Code), `.opencode/agents/` (OpenCode subagents, read-only except
tdd-guide and build-error-resolver) and `.codex/agents/` (Codex roles). Never edit a copy;
`just check` fails when one drifts. Codex roles inherit the parent session's sandbox (Codex ignores
their `sandbox_mode` line), so a role is read-only only when you start Codex with
`--sandbox read-only`; their instructions alone do not stop edits.
Start OpenCode with `scripts/opencode.sh` so skills load once.

## Card log (`docs/cards/LOG.md`, one row per attempt)
- Start: before your first change, add a row with the date, card, role, tool / model, attempt
  number, hours `0`, `just check` = `in progress`, review result `pending`.
- Stop: before you stop (done, failed or stuck), update that row: hours spent, the `just check`
  result (green, or red with the failing step) and short notes. No `|` inside a cell.
- The Architect fills in the review result, and after the merge sets the card's status to `Done`
  in the card and in `docs/cards/README.md` (with the next card's branch). On a
  `card/<ID>-<slug>` branch, `just check` and CI fail until the row exists.

## When stuck
If anything is ambiguous or a locked test looks wrong, write `docs/cards/<ID>.QUESTIONS.md`
with the exact question and stop. Do not guess. Two failed `just check` runs after your own
fixes = stop and report the output.

## Finish
Branch `card/<ID>-<slug>`, conventional commits, PR description from
`docs/cards/PR_TEMPLATE.md` (what changed, files, test output, open questions).
