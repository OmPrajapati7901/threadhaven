# ADR-0003: Python 3.14 with stdlib `uuid.uuid7()`

**Status**: Accepted
**Date**: 2026-10-12 (decided 2026-10-12 in card P0-01, step 1)

## Context

The plan left the Python version open between 3.13 and 3.14, to be settled by wheel availability
for the native dependencies we plan to use: `onnxruntime`, `sqlite-vec` and `pypdfium2`. Every
row uses a time-sortable UUIDv7 primary key (plan section 7). Python 3.14 adds `uuid.uuid7()` to
the standard library; on 3.13 we would need the third-party `uuid6` package. In P0-01 all three
native dependencies resolved with cp314 wheels for macOS 14+ arm64 and Linux x86_64.

## Decision

We pin Python 3.14 in `.python-version` and require `>=3.14` in the workspace `pyproject.toml`.
UUIDv7 keys come from the standard library `uuid.uuid7()`; we do not add `uuid6`.

## Alternatives considered

### Python 3.13 with the `uuid6` package
- **Pros**: the older, more widely supported release; every wheel already exists for it.
- **Cons**: one extra dependency for something the standard library now provides; an earlier
  migration to 3.14 later.
- **Why not**: the wheel check passed, so 3.13's only advantage did not apply.

## Consequences

### Positive
- One fewer dependency; UUIDv7 generation is standard and maintained with the interpreter.
- Ruff `target-version` and pyright use the newest syntax and typing features.

### Negative
- Some packages may publish 3.14 wheels later than 3.13 wheels.

### Risks
- A future dependency without cp314 wheels. Mitigation: check wheels before a card adds a native
  dependency; revisit this ADR if one blocks a card.
