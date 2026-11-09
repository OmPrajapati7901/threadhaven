---
paths:
  - "**/*.py"
  - "**/*.pyi"
---

# Python Security

> This file extends [common/security.md](../common/security.md) with Python specific content.

## Secret Management

- Provider keys and other credentials are `SecretStr` fields of `Settings` (`pydantic-settings`),
  filled from the git-ignored `.env` for now (ADR-0006; no Keychain); never read `os.environ` or
  use `python-dotenv`. Only the app's entry point passes `_env_file`; only the composition root
  calls `get_secret_value()` and passes the value to the client that needs it
- Never log a secret, put one in a prompt, or include one in an event or error message

## Security Scanning

- Ruff's `S` rules (the bandit checks) run in `just check`; do not add bandit separately
- Python dependency auditing tools need an ADR before being added

## Reference

See skill: `agent-security-hardening` for tool, policy, sandbox, fetch and memory code.
