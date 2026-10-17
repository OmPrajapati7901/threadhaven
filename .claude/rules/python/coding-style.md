---
paths:
  - "**/*.py"
  - "**/*.pyi"
---

# Python Coding Style

> This file extends [common/coding-style.md](../common/coding-style.md) with Python specific content.

## Standards

- Follow **PEP 8** conventions (line length 100, set in `ruff.toml`)
- Use **type annotations** on all function signatures; `X | None`, built-in generics
- Python 3.14 (ADR-0003)

## Immutability

Prefer immutable data structures. Pydantic v2 models (`frozen=True`) for anything that crosses
the API, journal or tool boundary; frozen dataclasses only for internal values:

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class User:
    name: str
    email: str

from typing import NamedTuple

class Point(NamedTuple):
    x: float
    y: float
```

## Formatting

- **ruff format** for code formatting (`just fmt`)
- **ruff** for linting and import sorting (its isort rules: `uv run ruff check --select I --fix .`)
- **pyright** for type checking (strict in contracts, core, db, providers, tools)
- Do not add black, isort or mypy

## Reference

See skill: `python-patterns` for comprehensive Python idioms and patterns.
