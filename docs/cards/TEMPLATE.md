<!-- markdownlint-disable MD025 -->
# Task card template

A card is the only thing a coding agent reads besides `AGENTS.md`. Write it so a weaker model can
finish it without making a design decision. Copy everything below the line into
`docs/cards/<ID>.md`, then replace every _italic instruction_.

**Definition of ready** (all must be true before a card is handed out):

- [ ] Every path under "Create / modify" is exact; nothing says "etc." or "somewhere".
- [ ] Every class, function and field the agent must create is spelled out under "Interfaces".
- [ ] Locked tests exist under `tests/locked/`, are committed, and fail for the right reason.
- [ ] The test command and the acceptance checks can be run by the agent without asking you.
- [ ] The card fits its size limit (generated files such as lockfiles, migrations output or shadcn
      components do not count).
- [ ] "Out of scope" names the tempting extra work the agent must not do.

**Status values:** `Draft` (Architect still writing) → `Ready` (definition of ready met) →
`In progress` → `In review` → `Done`.

---

# P0-00 — _Short imperative title_

| Tier | Role | Depends on | Estimate | Status |
| --- | --- | --- | --- | --- |
| _S, M or L_ | _Junior (OpenCode), Implementer (Codex) or Architect (Claude Code)_ | _card IDs_ | _hours_ | Draft |

## Goal

_One sentence describing the observable result, e.g. "`GET /api/v1/health` returns a typed
`HealthResponse` and the OpenAPI file exports identically twice."_

## Context

_Two or three sentences: why this exists and which plan section it implements
(`docs/plan.md` section N). No design choices are left open here._

## Read first

_At most five files, most important first. Include the plan section if needed. Cite the design
guide by section (`docs/guides/extensible-software.md` §3.6), never the whole guide._

- `AGENTS.md`
- _path_

## Create / modify

_Exact paths, each marked (create) or (modify). Nothing else may change._

- `path/to/file.py` (create)

## Do not touch

- `tests/locked/` in every package
- _anything an agent might be tempted to "fix" next to this work_

## Interfaces (copy exactly)

_Signatures, models, enums and constants, with imports. The agent fills in bodies only._

```python
```

## Steps

_Numbered, small, in order. Each step ends in something checkable._

1. _..._

## Tests

### Locked tests (written by the Architect before hand-off)

_File path and one line per behaviour the tests assert._

- `path/tests/locked/test_x.py`: _behaviour_

### Tests you add

_What the agent adds beside the locked tests (new branches, error paths). "None" is allowed._

## Acceptance checks

_Commands and observable results beyond the test suite. All must pass._

- [ ] `just check` is green
- [ ] _..._

## Out of scope

- _..._

## Size limit

_S: at most 3 files and 300 changed lines. M: at most 6 files and 600 changed lines. L: Architect
only. Generated files do not count._

## Escalation

Two red `just check` runs after your own fixes, or anything ambiguous: stop, write
`docs/cards/P0-00.QUESTIONS.md` with the exact question and the failing output, and hand back.
