# Testing Requirements

## What Must Be Tested

There is no coverage percentage gate. The gate is: the card's locked tests pass, and every new
branch and error path has a test of its own (playbook review checklist). Use `/test-coverage` to
find gaps.

Test types:
1. **Unit Tests** - pytest (with pytest-asyncio) for Python, Vitest for TypeScript
2. **Integration Tests** - API endpoints and database operations, through httpx against the app
3. **E2E Tests** - Playwright with the scripted fake model adapter, for flows touching `web` (not installed
   yet: required once the card that adds it lands)

## Test-Driven Development

The Architect writes each card's locked tests first (red); the implementer makes them green.
For any branch the locked tests do not reach:
1. Write test first (RED)
2. Run test - it should FAIL
3. Write minimal implementation (GREEN)
4. Run test - it should PASS
5. Refactor (IMPROVE)

## Troubleshooting Test Failures

1. Use **tdd-guide** agent
2. Check test isolation
3. Verify mocks are correct
4. Fix implementation, not tests. Never edit `tests/locked/`; if a locked test looks wrong, write
   `docs/cards/<ID>.QUESTIONS.md` and stop

## Agent Support

- **tdd-guide** - Use PROACTIVELY for new features, enforces write-tests-first

## Test Structure (AAA Pattern)

Prefer Arrange-Act-Assert structure for tests:

```typescript
test('calculates similarity correctly', () => {
  // Arrange
  const vector1 = [1, 0, 0]
  const vector2 = [0, 1, 0]

  // Act
  const similarity = calculateCosineSimilarity(vector1, vector2)

  // Assert
  expect(similarity).toBe(0)
})
```

### Test Naming

Use descriptive names that explain the behavior under test:

```typescript
test('returns empty array when no markets match query', () => {})
test('throws error when API key is missing', () => {})
test('falls back to substring search when Redis is unavailable', () => {})
```
