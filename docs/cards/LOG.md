# Card log

One row per attempt. After three weeks this gives your real hours-per-card rate.

| Date | Card | Role | Tool / model | Attempt | Hours | `just check` | Review result | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026-10-12 | P0-01 | Architect | Claude Code / Claude Opus 5.5 | 1 | 2.0 (session wall-clock) | green, also from a fresh copy | python-reviewer and react-reviewer: no critical or high; mediums fixed; follow-up review applied | Python 3.14 pinned (input for ADR-0003); added ruff.toml, size and card-log checks, extra import contracts; open follow-ups in the PR notes |
| 2026-10-12 | P0-02 | Architect | Claude Code / Claude Opus 5.5 | 1 | 0.5 (session wall-clock) | green | code-reviewer: approve, no critical, high or medium; low: AGENTS.md still says Python 3.13+ (follow-up) | ADRs 0001-0003; AGENTS.md commands match the justfile (all ran, gen is a P0-04 placeholder); ruff hook reformats .py on Write and Edit. Dry run opencode/space-bunny-free (opencode v2.0.26, opencode run): pass, read AGENTS.md, quoted only real rules, flagged that no list of five exists and asked instead of guessing |
