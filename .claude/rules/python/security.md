---
paths:
  - "**/*.py"
  - "**/*.pyi"
---

# Python Security

> This file extends [common/security.md](../common/security.md) with Python specific content.

## Secret Management

- Provider keys and other credentials come from the vault (plan section 9) at call time, passed to
  the code that needs them; never from `os.environ`, `.env` or `python-dotenv`
- Settings (`pydantic-settings`) hold only non-secret values and the vault key path
- Never log a secret, put one in a prompt, or include one in an event or error message

## Security Scanning

- Ruff's `S` rules (the bandit checks) run in `just check`; do not add bandit separately
- Python dependency auditing tools need an ADR before being added

## Reference

See skill: `agent-security-hardening` for tool, policy, sandbox, fetch and memory code.
