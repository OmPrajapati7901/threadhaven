---
description: Find untested branches and error paths, and generate the missing tests.
---

# Test Coverage

Find untested branches and error paths and generate the missing tests. Threadhaven has no coverage
percentage gate (`.claude/rules/common/testing.md`): the goal is a test for every branch and error
path, not a number. Never edit `tests/locked/`.

## Step 1: Run Coverage

Coverage tools are not project dependencies, so run them ad hoc:

| Side | Coverage Command |
|------|-----------------|
| Python | `uv run --with pytest-cov pytest --cov --cov-branch --cov-report=json` |
| TypeScript | `@vitest/coverage-v8` is not installed: read the tests and source instead, or ask for a card that adds it |

## Step 2: Analyze Coverage Report

1. Run the coverage command
2. Parse the output (JSON summary or terminal output)
3. List files with uncovered lines or branches, sorted worst-first
4. For each under-covered file, identify:
   - Untested functions or methods
   - Missing branch coverage (if/else, switch, error paths)
   - Dead code that inflates the denominator

## Step 3: Generate Missing Tests

For each under-covered file, generate tests following this priority:

1. **Happy path** — Core functionality with valid inputs
2. **Error handling** — Invalid inputs, missing data, network failures
3. **Edge cases** — Empty arrays, null/undefined, boundary values (0, -1, MAX_INT)
4. **Branch coverage** — Each if/else, switch case, ternary

### Test Generation Rules

- Python tests go in the package's `tests/` directory (never `tests/locked/`); TS tests sit beside the source: `foo.ts` → `foo.test.ts`
- Use existing test patterns from the project (import style, assertion library, mocking approach)
- Fake external dependencies; mock model calls with the scripted fake adapter
- Each test should be independent — no shared mutable state between tests
- Name tests descriptively: `test_create_user_with_duplicate_email_returns_409`

## Step 4: Verify

1. Run the full test suite — all tests must pass
2. Re-run coverage — verify improvement
3. If branches or error paths are still uncovered, repeat Step 3

## Step 5: Report

Show before/after comparison:

```
Coverage Report
──────────────────────────────
File                                   Before  After
packages/py/core/src/threadhaven_core/runs.py   45%   88%
apps/web/src/lib/format.ts                      32%   82%
──────────────────────────────
Uncovered error paths left: 0
```

## Focus Areas

- Functions with complex branching (high cyclomatic complexity)
- Error handlers and catch blocks
- Utility functions used across the codebase
- API endpoint handlers (request → response flow)
- Edge cases: null, undefined, empty string, empty array, zero, negative numbers
