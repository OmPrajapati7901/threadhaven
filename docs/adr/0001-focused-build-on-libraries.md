# ADR-0001: Build a focused app on libraries

**Status**: Accepted
**Date**: 2026-10-12 (decided 2026-10-11 as D1 in `docs/plan.md` section 15)

## Context

Threadhaven's value is in exact-action approvals, a recoverable run journal, verified citations,
and reviewable memory and skills (plan section 3). The agent behaviour must live in a Python
FastAPI backend, with thin TypeScript clients. The reference projects either have licences we
cannot adopt (Odysseus, Open WebUI), are TypeScript (Pi), or keep their loop outside an API
server and change quickly (Hermes Agent). Plan section 2 compared three approaches.

## Decision

We build our own focused application on permissively licensed libraries (FastAPI, SQLAlchemy,
Pydantic, the `openai` SDK and similar). We own the agent loop, run journal, policy, approvals,
memory and skills; no runtime or fork owns them. Related decisions: D3 and D25 (own loop, no
agent framework).

## Alternatives considered

### Fork a compatible project (Hermes Agent, MIT)
- **Pros**: 250–450 h to a first version instead of 450–700 h; working memory and skills on day one.
- **Cons**: its loop is a CLI and gateway process, not a FastAPI service; we diverge on day one and
  pay merge cost against a fast-moving upstream; upstream names must be removed.
- **Why not**: the interfaces we need (journal, approvals, events) would be rewritten anyway.

### UI around an existing runtime (Hermes API server, Pi over RPC)
- **Pros**: 150–300 h to a first version; the narrowest code base.
- **Cons**: approvals, memory and events belong to the runtime; policy splits between two
  processes; Pi violates the Python-backend constraint.
- **Why not**: the differentiators cannot be built on a runtime we do not control.

## Consequences

### Positive
- Full ownership of the run journal, approvals, memory and skills, which are the product.
- Clean licensing (MIT, BSD, Apache dependencies) and low lock-in.
- "Clients thin, backend owns policy" holds exactly.

### Negative
- Roughly 200–400 extra hours before the first useful version.
- Every capability a reference project already has must be rebuilt.

### Risks
- Scope creep toward reference-project breadth (plan risk 1). Mitigation: frozen MVP list and a
  monthly scope review.
- Revisit when a runtime offers exact-action approvals and journaling with a clean licence.
