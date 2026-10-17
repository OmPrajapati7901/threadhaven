---
description: Comprehensive React/JSX code review for hook correctness, render performance, accessibility, and React-specific security. Invokes the react-reviewer agent (and typescript-reviewer alongside on TSX/JSX changes).
---

# React Code Review

This command invokes the **react-reviewer** agent for React-specific code review. For pull requests touching `.tsx`/`.jsx` files, both `react-reviewer` and `typescript-reviewer` should run — each owns a distinct lane.

## What This Command Does

1. **Identify React Changes**: Find modified `.tsx`/`.jsx` files (and React-containing `.ts`/`.js` files) via `git diff`
2. **Run Lint**: Execute `pnpm biome ci .` (Biome's React hook and a11y rules; there is no ESLint here)
3. **Typecheck**: Run `pnpm turbo run typecheck`
4. **Review React Lanes Only**: Hook rules, accessibility, render performance, React-specific security
5. **Generate Report**: Categorize issues by severity (CRITICAL / HIGH / MEDIUM)

## When to Use

Use `/react-review` when:

- A PR or commit touches `.tsx`/`.jsx` files
- After writing or modifying React components, custom hooks, or pages
- Before merging React code
- Auditing accessibility on UI components
- Reviewing a new hook for rules-of-hooks and dependency correctness

For pure `.ts`/`.js` changes with no React imports, use `/code-review` (general) or invoke `typescript-reviewer` directly.

## Scope vs `/code-review` and TypeScript Review

| Tool | Scope |
|---|---|
| `react-reviewer` (this command) | Hooks rules, JSX, a11y, React-specific security, render perf |
| `typescript-reviewer` | Generic TS/JS — `any` abuse, async correctness, Node security |
| `security-reviewer` | Project-wide security audit |
| `/code-review` | Generic uncommitted-changes or PR review |

On a TSX/JSX PR, invoke both `react-reviewer` and `typescript-reviewer`. Findings from each are non-overlapping by design.

## Review Categories

### CRITICAL (Must Fix)

- `dangerouslySetInnerHTML` on model output, fetched content or user input
- `href`/`src` with unvalidated user URLs (`javascript:`, `data:`)
- Secret in client bundle (any `VITE_*` value; the web app holds no secrets)
- `localStorage`/`sessionStorage` for session tokens
- Conditional hook calls (violates Rules of Hooks)
- Direct state mutation
- Hook called outside a component or custom hook

### HIGH (Should Fix)

- Missing `useEffect`/`useMemo`/`useCallback` deps (suppressed `useExhaustiveDependencies` without justification)
- Effect for derived state
- Effect missing cleanup
- Stale closures in handlers/intervals
- Accessibility violations (missing labels, non-semantic interactive elements, ARIA misuse)
- `key={index}` in dynamic lists
- Duplicated state, useEffect chains

### MEDIUM (Consider)

- Over-memoization without measured win
- Inline new object/function as prop to memoized child
- Suspense at route root only (no progressive reveal)
- Long lists without virtualization
- High-frequency value via `useContext`
- Roll-your-own validation in non-trivial forms
- Prop drilling beyond 3 levels
- Component over 200 lines (files over 300 fail `just check`)
- Class components in new code

## Automated Checks Run

```bash
# Lint and format (Biome: React hook rules, a11y rules)
pnpm biome ci .

# Typecheck
pnpm turbo run typecheck

# Component tests
pnpm --filter @threadhaven/web test

# Supply-chain
pnpm audit
```

Biome is the only linter. Never flag a missing ESLint plugin, and never suggest editing `biome.json`.

## Example Usage

````text
User: /react-review

Agent:
# React Code Review Report

## Files Reviewed
- src/components/UserCard.tsx (modified)
- src/hooks/useUser.ts (new)

## Lint Results
PASS: biome clean
PASS: typecheck clean

## Issues Found

[CRITICAL] Unsanitized dangerouslySetInnerHTML
File: src/components/UserCard.tsx:42
Issue: Model output rendered as raw HTML.
Why: XSS via script or tracking markup injected into model output or fetched pages.
Fix: Render as text (a sanitizer is a new dependency and needs a card):
```tsx
<div>{message.text}</div>
```

[HIGH] Effect cleanup missing
File: src/hooks/useUser.ts:18
Issue: Raw `fetch` in an effect; no cancellation, cache or typed response.
Fix: Use TanStack Query over the generated client, which cancels and caches:
```ts
const { data: user } = useQuery({
  queryKey: ["user", id],
  queryFn: ({ signal }) => getUser({ path: { id }, signal }),
});
```

## Summary
- CRITICAL: 1
- HIGH: 1
- MEDIUM: 0

Recommendation: FAIL: Block merge until CRITICAL issue is fixed
````

## Approval Criteria

| Status | Condition |
|---|---|
| PASS: Approve | No CRITICAL or HIGH issues |
| WARNING: Warning | Only MEDIUM issues (merge with caution) |
| FAIL: Block | CRITICAL or HIGH issues found |

## Integration with Other Commands

- Use the `build-error-resolver` agent first if the build is broken
- Run `just test web` to ensure component tests pass
- Run `/react-review` before merging
- Use `/code-review` for non-React-specific concerns on the same PR

## Related

- Agent: `agents/react-reviewer.md`
- Companion agent: `agents/typescript-reviewer.md` (run alongside for TSX/JSX PRs)
- Skills: `skills/react-patterns/`, `skills/react-testing/`, `skills/frontend-a11y/`
- Rules: `.claude/rules/react/`
