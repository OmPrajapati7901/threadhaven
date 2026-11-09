# ADR-0005: Run the agent loop on LangGraph and LangChain chat models, traced to Langfuse

**Status**: Accepted, amended 2026-11-07 (Langfuse only; LangSmith dropped); Keychain keys
superseded by ADR-0006 (2026-11-09)
**Date**: 2026-11-07 (decided by the owner on 2026-11-07; supersedes ADR-0004 in part and amends
ADR-0001)

## Context

P0 finished with our own loop (`AgentLoop`, about 680 lines), our own run journal and supervisor
(ADR-0004), and one `ModelAdapter` protocol on the `openai` SDK (D4). The owner, who knows
LangGraph well, decided to move the runtime onto the LangChain stack before M1. The reasons:
- graph orchestration for the M3 approval path and the P2 sub-agents;
- one model interface for every provider;
- hosted tracing.

The evidence against this is on record and was weighed:
- In spike S4 (`docs/spikes/S4.md`), LangGraph's checkpointer saved only about 40–60 lines over
  our journal.
- A LangGraph node re-ran from its top on resume (an effect before `interrupt()` ran twice).
- LangGraph has no lease, owner or recovery, so our supervisor stays.
- Its SQLite saver's `setup()` failed with "database is locked" when it shared the app's file.
- It adds about 38 transitive packages.

A fan-out prototype (2026-10-31, langgraph 1.2.16, a scratch folder outside the repository)
showed that the following work correctly:
- `Send` fan-out to subgraphs;
- results kept per sibling across a SIGKILL;
- parallel `interrupt()` approvals surfacing on the parent and answered with one
  `Command(resume={id: ...})`;
- a stale action hash rejected.

The same prototype found these gaps:
- children are tasks in the parent's checkpoint, not runs;
- an exception in one child aborts the parent call;
- resuming replays the finished children's updates and re-runs pending `interrupt()` nodes;
- nothing resumes a run on its own.

Checked on 2026-11-07 with releases at least two weeks old (langgraph 1.2.17, langchain-core
1.7.0, langchain-openai 1.7.2, langchain-anthropic 1.7.6, langsmith 0.14.12, langfuse 5.0.4):
- Importing `langchain_core` on Python 3.14 raises a `DeprecationWarning` from
  `langsmith._internal._beta_decorator` (`asyncio.iscoroutinefunction`). langsmith 0.14.17, the
  newest release, still does this. Under pytest's `filterwarnings = ["error"]`, every test that
  imports LangChain would fail at collection. No other warning appears.
- Pyright strict flags `langgraph.graph` (no type information shipped) and calls such as
  `StateGraph.add_node`, `compile`, `ainvoke` and `bind_tools` as partially unknown.
- `init_chat_model` is only in the umbrella `langchain` package, not in `langchain_core`.

## Decision

1. **LangGraph runs the agent loop.**
   - `AgentLoop` keeps its name and its place behind `RunExecutor`, but drives a `StateGraph`
     whose nodes call our phase modules.
   - The prebuilt agents (`langgraph.prebuilt`, `create_react_agent`, `create_agent`,
     `ToolNode`) are banned, because they would bypass `policy.decide()` and the registry.
     An AST test in core enforces this, since import-linter sees external packages only by their
     top-level name.
2. **LangGraph's checkpointer owns the resume position.**
   - It is the official `AsyncSqliteSaver` on its own file, `<data_dir>/graph.sqlite`
     (`thread_id` = run id, `durability="sync"`), not on the app database. That way it never
     contends with the app's `BEGIN IMMEDIATE` writers.
   - The app database stays the source of truth for run state.
   - Steps keep their lifecycle for the timeline, usage and discarded text, but no longer store
     the transcript.
   - `RunExecutor.execute` drops its `resume` argument.
   - Approvals (M3) will use `interrupt()` in a node of its own, and sub-agents (P2) will use
     `Send`.
3. **LangChain chat models replace `ModelAdapter`.**
   - `threadhaven_providers` builds a `BaseChatModel`:
     - `ChatOpenAI` for every OpenAI-compatible endpoint (OmniRoute, OpenAI, OpenRouter, Ollama,
       LM Studio, vLLM);
     - `ChatAnthropic` for Anthropic;
     - one more `match` arm, plus its `langchain-<name>` package, for each further provider.
   - We do not take the `langchain` package for `init_chat_model`.
   - Chat models get `max_retries=0`. The model node keeps our jittered retry with the clock and
     sleep passed in. LangGraph's `RetryPolicy` is not used, because it sleeps on the real clock.
   - Vendor exception types stay in providers behind `classify_error()`, which returns the
     existing `ProviderError` contract.
   - The scripted fake becomes a `BaseChatModel` that reads the same JSON script, so the e2e
     fixture and `THREADHAVEN_FAKE_SCRIPT` keep working.
4. **Tracing goes to Langfuse, optional, always on when configured, with full content.**
   - Amended the same day by the owner: LangSmith is dropped for now. The first version of this
     decision traced to both. `trace_backends` stays a list, so LangSmith (or another backend) is
     one more value and one more callback in a later card.
   - `langsmith` is still installed, because `langchain-core` depends on it, but no package
     imports it (`.importlinter` contract `no-langsmith`).
   - The callback is built in `apps/api` from settings, with keys read from the Keychain, and is
     passed into the loop's run config. (Superseded by ADR-0006, 2026-11-09: the keys come from
     `.env`, no Keychain.)
   - Code never reads `LANGFUSE_*` (or `LANGSMITH_*`) environment variables.
   - Langfuse gets its own OpenTelemetry tracer provider, so the app's provider (P0-23) is left
     alone.
   - Traces carry private document text to hosted services; the owner accepts this.
5. **What stays ours**, because it is the product and LangGraph has no equivalent:
   - `run_events` with a gapless `seq` and SSE replay. LangGraph's stream modes are not used for
     clients, since they cannot be replayed after a reconnect.
   - The run state machine through `check_transition()`.
   - Supervisor leases, heartbeats and `recover()`.
   - `policy.decide()` and the `ToolRegistry`.
   - Budgets, effect claims and action-hash approvals.
   - The contracts and the OpenAPI document (no client changes).
6. **Rule changes the owner approved with this ADR:**
   - **Locked tests:** the Architect replaces the locked tests named in cards P1-01 to P1-03,
     each in a commit of its own before hand-off. Every old assertion is mapped to a new one in
     the card, and none is weakened. Implementers still never touch `tests/locked/`.
   - **pytest warnings:** one filter is added to `filterwarnings`, for exactly the langsmith
     message and module above (P1-01). Every other warning stays an error.
   - **Pyright strict:** stays on. The few modules that touch LangGraph carry a file-level
     `# pyright:` comment turning off `reportMissingTypeStubs` and `reportUnknownMemberType`,
     with a reason. No config file changes.
   - **Layers (`.importlinter`, `AGENTS.md`):**
     - `langgraph` only in core;
     - `langchain_openai` and `langchain_anthropic` only in providers;
     - `langfuse` only in apps/api, and no direct `langsmith` import anywhere;
     - no framework in contracts or db;
     - `langchain` and `litellm` stay banned everywhere.

Plan decisions D3, D4, D25 and D28 are revised, and D29 is added (`docs/plan.md` section 15).

## Alternatives considered

### Keep the own loop (ADR-0004, the Architect's recommendation)
- **Pros**: no rewrite; no new packages; one store; P0's locked tests and harness unchanged.
- **Cons**: no graph runtime for approvals and fan-out; one adapter per provider family; no
  hosted tracing.
- **Why not**: the owner's decision.

### LangGraph for orchestration only (no checkpointer, own model adapters)
- **Pros**: every locked test stays; smallest change.
- **Cons**: keeps most of the code LangGraph would replace; no `interrupt()`.
- **Why not**: the owner chose the full stack.

### Official SQLite saver on the app database, or a custom saver on our engine
- **Pros**: one file, so backup and transactions span runs and checkpoints.
- **Cons**: the shared file failed in S4; a custom saver tracks every change to
  `BaseCheckpointSaver`.
- **Why not**: a separate file is the smallest correct option. Its cost is a second file to back
  up.

## Consequences

### Positive
- Provider breadth, `interrupt()` for M3 and `Send` for P2 come from maintained libraries.
- Traces of every run in Langfuse.

### Negative
- About 40 new packages; the supply-chain risk (plan risk 6) grows.
- Two state stores (app database and `graph.sqlite`). A crash between a node's app-database
  commit and its graph checkpoint re-runs that node, so effect claims stay mandatory before any
  non-read tool (M3), as before.
- Graph checkpoints are msgpack blobs in LangGraph's format, not JSON with our `v`. The graph
  state carries `v`. Upgrades of `langgraph-checkpoint` need a compatibility test with a stored
  fixture before merging.
- About 37–50 hours before M1 starts (cards P1-00 to P1-04).
- Coding agents trained on older LangChain APIs may write outdated calls; the cards pin the
  interfaces.

### Risks
- **Hosted traces contain private document text** (plan risk 15). Mitigation: tracing is
  configured per backend and can be turned off by clearing `trace_backends`.
- **LangGraph replay semantics:** a node re-runs from its top on resume. Mitigation: one tool
  call per node run; approval waits in their own node; locked resume tests in P1-03; the kill -9
  harness (P0-22) with unchanged thresholds.
- **An in-flight run from before the upgrade has no graph checkpoint.** It restarts from its
  history once, and its earlier steps are discarded.
- **Revisit when:** the M3 approval path or the P2 sub-agents need more than one workaround for
  LangGraph's replay semantics, or a LangGraph upgrade breaks a stored checkpoint.
