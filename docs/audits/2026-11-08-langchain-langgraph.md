# Audit and work plan: hand-built code vs LangChain / LangGraph (2026-11-08)

The owner asked for the least-custom path: use a LangChain or LangGraph feature where one does
the job, extend an official interface where one is missing, and build our own only when a stated
requirement forces it. Earlier conclusions (ADR-0005, AGENTS.md, card text, review notes) were
treated as unverified. Every verdict below comes from the code on `card/P1-02-langgraph-loop`
and the installed library sources, checked by running throwaway snippets.

Installed: langchain-core 1.7.6, langgraph 1.2.20, langgraph-prebuilt 1.1.1,
langgraph-checkpoint 4.3.1, langchain-openai 1.7.4, langchain-anthropic 1.7.10, tenacity 9.2.1.

## 1. Verdicts

| Area (our code) | Library equivalent checked | Verdict | Card |
|---|---|---|---|
| Graph, routes (`loop/graph.py`) | `StateGraph`, `add_messages` | Use (already) | P1-02 |
| Loop state (`LoopState`) | `MessagesState` | Use: subclass it | P1-03 |
| Nodes as closures, graph compiled per run (`loop/agent.py`) | `context_schema` + `Runtime[Ctx]`, `ainvoke(context=...)` | Use: compile once | P1-03 |
| Graph step backstop (`GraphRecursionError` catch) | `langgraph.managed.RemainingSteps` | Use | P1-03 |
| Resume journal (transcript per step) | `AsyncSqliteSaver` (langgraph-checkpoint-sqlite 3.1.3) | Use | P1-03 |
| Message conversion (`loop/messages.py`, `ChatMessage` in core) | LangChain messages end to end | Use | P1-03 |
| Partial-answer resume of parallel calls (`unanswered_calls`) | `Send` per call + checkpointer pending writes | Use | P1-03 |
| Tool execution (`loop/tool_step.py`, `tools/registry.py`) | `ToolNode(awrap_tool_call=...)` | Keep ours (a custom node is LangGraph's extension point); `ToolNode` rejected, see section 2 | — |
| `policy.decide()` | none | Custom (security) | — |
| `validate_history` | none in core | Custom (owner: internal bug, caught before a billable call) | P1-03 ports it |
| Retry and backoff (`model_step.py`) | `with_retry` (does not retry `astream`), `RetryPolicy` (no sleep injection) | Custom | — |
| Stream reading and cancel (`model_stream.py`) | task cancellation reaches `_astream` at once, but has no cleanup bound | Custom (owner: keep the 1 s bound and queued usage) | — |
| Prompt token estimate (`budget/guard.py`) | `count_tokens_approximately` | Custom, byte-identical after P1-03 (owner: lower estimates would change enforcement) | P1-03 |
| Delta coalescing, run_events, bus, SSE replay, supervisor, leases, state machine, usage ledger, budgets | stream modes and callbacks are not persisted or replayable; callbacks are observers | Custom | — |
| Key redaction (`loop/redact.py`) | none in core; `detect-secrets` rejected | Custom, broadened | P1-04 |
| Vendor error classification (`providers/errors.py`) | none (LangChain re-raises vendor types) | Custom | — |
| Model factory (`providers/chat_models.py`) | `init_chat_model` is only in the banned `langchain` package | Use the classes directly (already) | — |
| Scripted models (`scripted_chat.py`, evals `RecoveryChatModel`) | `GenericFakeChatModel` (no usage, no error injection, real sleep) | Extend `BaseChatModel` (already) | — |
| Tracing | LangChain callbacks + Langfuse `CallbackHandler` | Use | P1-04 |
| `kb_search` (SQLite FTS5 bm25), `workspace.read_file` | `BM25Retriever`, `ReadFileTool` in langchain-community | Custom (community rejected, section 3) | — |
| Approvals (M3) | `interrupt()`, `Command` | Use later | M3 |

## 2. Evidence for the decisions that changed earlier claims

- **ToolNode does not satisfy "the wrapper covers every path"** (owner's condition):
  - With only `awrap_tool_call` set, a synchronous graph `invoke()` ran a denied write tool
    (`langgraph/prebuilt/tool_node.py:1061` runs the tool directly when `wrap_tool_call` is
    `None`).
  - Given the graph state on a plain edge, it ran both tool calls in one node execution.
  - With the registry mandatory, the wrapper would call `registry.call` and never `execute()`,
    so `ToolNode` would add only message assembly.
  - Earlier claims corrected: "ToolNode always bypasses policy" was wrong (the async wrapper does
    intercept every async call, including unknown names); "ToolNode always runs all calls in one
    node" was wrong (`Send(ToolCallWithContext)` gives one task per call).
- **Send per call resumes natively**: two calls as two tasks with `InMemorySaver`, the second
  crashing, then `ainvoke(None)` again: calls made `['a', 'b', 'b']`, the finished call not
  repeated.
- **Cancel**: `astream().aclose()` returns in 0 s and leaves cleanup running; cancelling the
  graph task delivers `CancelledError` into `_astream` at once, but waits for the provider's own
  cleanup (2 s in the test), which is why `model_stream.py` keeps its 1 s bound.
- **Retries**: `with_retry(...).astream` raised on the first failure (one call); `RetryPolicy`
  fields have no sleep or clock, and `pregel/_retry.py` sleeps on the real clock.
- **Runtime context and RemainingSteps**: both work in 1.2.20 (a node read
  `runtime.context`; `remaining_steps` counted 5, 4, 3, 2 under `recursion_limit=6`).

## 3. Libraries

| Library | Result | Decision |
|---|---|---|
| langgraph-checkpoint-sqlite 3.1.3 (+aiosqlite) | resolves with our pins | add (P1-03) |
| langfuse 5.2.0 (28 packages) | has `mask=` and `tracer_provider=` | add (P1-04), with `mask` applying `redact_keys` |
| langchain-community 0.4.2 (49 packages) | pulls `langchain-classic` (the banned umbrella), numpy, aiohttp | reject |
| rank-bm25 | SQLite FTS5 already ranks with bm25 and gives snippets | reject |
| detect-secrets 1.5.0 | misses `sk-proj-` and `sk-ant-`, returns truncated values; entropy plugins flag ordinary text | reject; broaden `redact.py` instead |
| langchain-tests 1.1.9 (51 packages) | generic chat-model checks, not our four contract rules | optional, not planned |

## 4. Work plan

Order matters: W1 needs the checkpointer, and W2 needs the loop's callbacks (P1-02).

### W0. Ship P1-02 (now, on the owner's word)
- Commit the implementation, push, PR against `pre-release`; the PR says CI did not run on #37
  and #38, so local `just check` is the gate.
- Owner: the live OmniRoute check.

### W1. P1-03, extended (Architect; card amended 2026-11-08)
1. Locked tests first, in one commit: resume, supervisor, store, history, graph routes,
   contracts `test_model_io`; new `test_checkpoints.py`, `test_parallel_tools.py`,
   `test_prompt_estimate.py`. Capture the prompt-estimate fixture from the P1-02 code before
   anything changes.
2. `loop/checkpoints.py` and settings (`AsyncSqliteSaver` on `<data_dir>/graph.sqlite`).
3. LangChain-native messages: `runs/transcript.py`, `history.py` (keeps `validate_history`),
   `context.py`, `tool_step.py`, `model_step.py`, `model_stream.py`; `prompt_json` in the budget.
4. Graph: `LoopState(MessagesState)` with a `sources` reducer and `remaining_steps`;
   `context_schema` + `Runtime`, compiled once; `Send` per unanswered call.
5. Protocol, supervisor and store: `execute` loses `resume`; steps stop storing the transcript.
6. Lifespan and recovery worker open the checkpointer.
7. Deletions: `loop/messages.py` (unless a row helper is needed), `graph.transcript_of`,
   `Transcript.from_checkpoint`, `last_checkpoint`, `decode_checkpoint`, the
   `GraphRecursionError` catch and `GRAPH_STEPS_PER_TURN`, the closures in `agent._nodes`;
   `ChatMessage` and `ModelRequest` from contracts once unused.
8. Acceptance: `just check`, `just recovery` seeds 0-4 with unchanged thresholds, `just e2e`,
   `just check-drift`, and the card's manual kill -9 check.

### W2. P1-04, extended (Implementer; card amended 2026-11-08)
- Langfuse 5.2 with its own tracer provider and `mask` applying `redact_keys` to every string.
- `redact.py` gains AWS, GitHub, JWT and Langfuse key patterns, each with a test and a
  non-secret look-alike.
- Acceptance: the card's locked tracing tests plus the mask test; `just check`.

### W3. Backlog (only when the trigger appears; `docs/guides/README.md`)
- Wrap `KeywordIndex` as a `BaseRetriever` when a second retriever (embeddings, M-later) exists.
- Revisit `ToolNode` if a later langgraph-prebuilt makes the sync path go through the async
  wrapper and can be limited to one call per execution; re-run the section 2 checks first.
- `langchain-tests` standard tests for the scripted model, if a provider bug slips past our
  contract suite.

## 5. Risks

- Parallel tool tasks write `sources` together: without the reducer, LangGraph rejects the step.
- The prompt estimate must stay byte-identical, or budgets move: the fixture test guards it.
- LangGraph's pending-writes behaviour is relied on for resume; a langgraph upgrade needs
  `test_parallel_tools.py` and `just recovery` green before merging (ADR-0005 already requires a
  checkpoint compatibility test).
