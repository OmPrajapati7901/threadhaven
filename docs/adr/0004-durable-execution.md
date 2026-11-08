# ADR-0004: Own durable run journal; no DBOS Transact or LangGraph

**Status**: Superseded in part by [ADR-0005](0005-adopt-langgraph-and-langchain.md) (2026-11-07): LangGraph's checkpointer now owns the resume position; the lease, supervisor, run events and state machine stay as decided here
**Date**: 2026-10-18 (decided 2026-10-18 in spike S4, `docs/spikes/S4.md`)

## Context

Differentiator D2 is a recoverable run journal: after a crash, restart or laptop sleep, a run
resumes from its last checkpoint without repeating completed side effects, including a run that
was waiting for an approval. Cards P0-12 (run store: runs, steps, checkpoints, event log) and
P0-13 (supervisor: leases, heartbeats, recover) specify our own journal on SQLite with
`BEGIN IMMEDIATE`. The plan named two alternatives to test first: DBOS Transact (durable
workflows on SQLite or Postgres) and LangGraph's SQLite checkpointer, with interrupts for human
approval. D25 says to adopt LangGraph for orchestration only if it gives correct
resume-with-approval in clearly less code than our journal; the same bar applies to DBOS.

Spike S4 built each option as a 3-step run on Python 3.14.5. Step 2 waited for an approval. The
process was SIGKILLed during the wait and again inside step 3, then resumed in fresh processes.
All three were correct:
- No succeeded step repeated its effect.
- The approval wait survived the kill.
- The interrupted step re-ran from its start, at least once.

Prototype sizes: DBOS 39 lines, LangGraph 50, own journal 87.

## Decision

We keep our own durable run journal as specified in P0-12 and P0-13: SQLAlchemy tables for runs
(with lease columns), steps (with versioned JSON checkpoints) and run events (with a gapless
`seq`). An in-process supervisor holds a DB lease with a heartbeat, and `recover()` re-acquires
expired leases on startup. We do not adopt DBOS Transact or LangGraph (in line with D25 and
ADR-0001).

## Alternatives considered

### DBOS Transact 3.3.0 (MIT) with its SQLite system database
- **Pros**: smallest prototype (39 lines); durable `recv` / `send` for approvals; official SQLite
  support that uses `BEGIN IMMEDIATE` with a 30 s busy timeout; worked in the same file as an app
  writer (30 concurrent workflows, 0 errors).
- **Cons**:
  - It keeps its own state next to ours: step outputs are pickled, in a second (sync) engine.
  - It does not replace `run_events`, the run state machine, action-hash approvals or effect
    claims.
  - Recovery is by executor id when a process launches, not by lease.
  - A pending run was orphaned after a one-line code edit, because the app version is a hash
    of the source; avoiding that needs manual `application_version` pinning.
- **Why not**: it saves only the step and checkpoint bookkeeping (roughly 40–60 lines), not
  clearly less code. In exchange it adds an opaque state store, workflow-determinism and
  versioning rules, and a new failure mode we measured.

### LangGraph 1.2.16 with langgraph-checkpoint-sqlite 3.1.2 (MIT)
- **Pros**: `interrupt()` / `Command(resume=…)` model approvals directly; WAL; worked next to an
  app writer with 30 concurrent graphs.
- **Cons**:
  - A node re-runs from its top on resume, so a side effect placed before `interrupt()` ran
    twice (measured).
  - It has no lease, owner or recovery, so all of P0-13 would still be ours.
  - The caller that resumes executes the rest inline.
  - The agent loop would have to be expressed as a graph keyed by node names, with msgpack
    state blobs.
  - About 38 transitive packages, including langchain-core and langsmith.
  - Under a writer that never pauses, `setup()` failed with "database is locked".
- **Why not**: no code saving beyond the checkpoint table, plus lock-in to its graph and replay
  semantics. D25's adoption condition was not met.

## Consequences

### Positive
- One store, one engine and one set of transaction rules (`BEGIN IMMEDIATE`, short sessions)
  for runs, events, approvals and effect claims. Checkpoints stay plain JSON with `v`.
- Resume semantics are ours and testable with a fake clock; no new dependencies.

### Negative
- We write and maintain the lease, heartbeat and recover code (P0-13, about 200 lines) and the
  kill -9 harness (P0-22).

### Risks
- Subtle lease bugs. S4 found two that P0-13 must address:
  - A run waiting for approval has no task to heartbeat its lease, so the supervisor clears the
    lease at `waiting_approval`, and the approval decision resubmits the run.
  - A task that wakes after a laptop sleep must detect that its lease was lost (heartbeat
    `rowcount == 0`) and stop.

  Mitigation: locked tests in P0-13 and the P0-22 harness.
- Revisit when runs move to several worker processes on Postgres (plan section 6, scale-out
  triggers); DBOS's queues and recovery would then be worth re-measuring.
