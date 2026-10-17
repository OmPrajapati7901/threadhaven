---
paths:
  - "**/*.py"
  - "**/*.pyi"
---
# Python Testing

> This file extends [common/testing.md](../common/testing.md) with Python specific content.

## Framework

Use **pytest** with **pytest-asyncio** (`asyncio_mode = "auto"`, so async tests need no marker)
and **hypothesis** for property tests. Run one package with `just test <package>`, everything with
`just check`.

## Coverage

There is no coverage gate (see [common/testing.md](../common/testing.md)). `pytest-cov` is not a
dependency; for a one-off report use `uv run --with pytest-cov pytest --cov --cov-report=term-missing`.

## Test Organization

- Tests live in `packages/py/<name>/tests/` and `apps/api/tests/`; the Architect's locked tests in
  `tests/locked/`, which you never edit
- Organize by directory, not by custom markers: pytest runs with `--strict-markers` and no custom
  markers are registered, so `@pytest.mark.unit` fails
- Test the API through `httpx.AsyncClient(transport=ASGITransport(app=create_app()))`
- Mock model calls with the scripted fake adapter, never a real provider

## Reference

See skill: `python-testing` for detailed pytest patterns and fixtures.
