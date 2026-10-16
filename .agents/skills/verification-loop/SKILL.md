---
name: verification-loop
description: Run a six-phase verification of a Claude Code session's work — build, type check, lint, tests, security grep, and diff review — then produce a PASS/FAIL verification report. Use when verifying work after completing a feature or refactor, before creating a PR, or when quality gates must pass.
license: MIT
---

> **Threadhaven overrides (take precedence over the text below):**
> - `just check` runs phases 2-4 in one go; `just gen` must leave no diff once P0-04 replaces its placeholder.
> - Never run the secret grep against `.data/` or vault files; never print secret values in the report.


# Verification Loop Skill

A comprehensive verification system for Claude Code sessions.

## When to Use

Invoke this skill:
- After completing a feature or significant code change
- Before creating a PR
- When you want to ensure quality gates pass
- After refactoring

## Verification Phases

### Phase 1: Build Verification
```bash
set -o pipefail  # report the build's exit status, not tail's
pnpm turbo run build 2>&1 | tail -20
```

If build fails, STOP and fix before continuing.

### Phase 2: Type Check
```bash
set -o pipefail
pnpm turbo run typecheck 2>&1 | sed -n '1,30p'   # TypeScript
uv run pyright 2>&1 | sed -n '1,30p'             # Python
```

Report all type errors. Fix critical ones before continuing.

### Phase 3: Lint Check

Use `sed` to limit displayed output while consuming the whole stream. This keeps a
successful linter from failing on SIGPIPE when `pipefail` is enabled.
```bash
set -o pipefail
pnpm biome ci . 2>&1 | sed -n '1,30p'                                   # TypeScript
uv run ruff check . 2>&1 | sed -n '1,30p'                               # Python
uv run ruff format --check . && uv run lint-imports                     # format, layers
uv run python scripts/check_sizes.py && uv run python scripts/sync_agents.py --check
```

### Phase 4: Test Suite
```bash
set -o pipefail
uv run pytest 2>&1 | tail -30
pnpm turbo run test 2>&1 | tail -30
```

Report:
- Total tests: X
- Passed: X
- Failed: X
- Locked tests (`tests/locked/`): unchanged (`git diff main --stat -- '**/tests/locked/**'` is empty)

There is no coverage gate; `/test-coverage` lists untested branches when needed.

### Phase 5: Security Scan
```bash
# Check for secrets
grep -rln "sk-" --include="*.py" --include="*.ts" --include="*.tsx" --exclude-dir=.data --exclude-dir=node_modules --exclude-dir=.venv . 2>/dev/null | head -10
grep -rln "api_key" --include="*.py" --include="*.ts" --include="*.tsx" --exclude-dir=.data --exclude-dir=node_modules --exclude-dir=.venv . 2>/dev/null | head -10

# Check for console.log and print
grep -rn "console.log" --include="*.ts" --include="*.tsx" apps packages 2>/dev/null | grep -v node_modules | head -10
uv run ruff check --select T20 .   # print() outside scripts/
```

### Phase 6: Diff Review
```bash
# Show what changed against main, and compare with the card's "Create / modify" list
git diff main --stat
git status --short
```

Review each changed file for:
- Unintended changes
- Missing error handling
- Potential edge cases

## Output Format

After running all phases, produce a verification report:

```
VERIFICATION REPORT
==================

Build:     [PASS/FAIL]
Types:     [PASS/FAIL] (X errors)
Lint:      [PASS/FAIL] (X warnings)
Tests:     [PASS/FAIL] (X/Y passed, locked tests unchanged)
Security:  [PASS/FAIL] (X issues)
Diff:      [X files changed]

Overall:   [READY/NOT READY] for PR

Issues to Fix:
1. ...
2. ...
```

## Continuous Mode

For long sessions, run verification every 15 minutes or after major changes:

```markdown
Set a mental checkpoint:
- After completing each function
- After finishing a component
- Before moving to next task

Run: /verify
```

## Integration with Hooks

This skill complements PostToolUse hooks but provides deeper verification.
Hooks catch issues immediately; this skill provides comprehensive review.
