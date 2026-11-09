# ADR-0006: Secrets come from the `.env` file for now, not the macOS Keychain

**Status**: Accepted
**Date**: 2026-11-09 (decided by the owner on 2026-11-09; supersedes the Keychain parts of
ADR-0005 decision 4 and of plan D29)

## Context

P0-11 read the model provider key from the macOS Keychain through `keyring`
(`THREADHAVEN_MODEL_KEY_REF="service/username"`), with the key itself in a git-ignored `.env` as a
development fallback. P1-04 read the Langfuse keys the same way, from Keychain refs only.

The owner runs Threadhaven alone, on one machine, and configures everything else in `.env`. The
Keychain step (`security add-generic-password`, one ref per key) is extra setup for every new key,
and it is the one part of the configuration that `.env.example` cannot show. The owner decided to
take the Keychain out for now, for OmniRoute and every other key.

## Decision

1. **Every secret comes from the git-ignored `.env` file** (or a real environment variable, which
   wins over the file), through `Settings`:
   - `THREADHAVEN_MODEL_API_KEY`: the model provider key (OmniRoute, OpenAI-compatible or
     Anthropic). Unset means the literal key `local`, for an endpoint that needs none.
   - `THREADHAVEN_LANGFUSE_PUBLIC_KEY` and `THREADHAVEN_LANGFUSE_SECRET_KEY`: required when
     `trace_backends` lists `langfuse`; start-up fails naming the missing setting.
2. **Each secret is a `SecretStr`**, so it is masked in `repr`, never logged and never in an error
   or event. Only the composition root in `apps/api` unwraps it, to hand it to the client.
3. **The Keychain is gone**: the `model_key_ref`, `langfuse_public_key_ref` and
   `langfuse_secret_key_ref` settings, `wiring.read_key` and the `keyring` dependency are removed.
4. **What stays**:
   - Code never reads `.env` itself: only the app's entry point passes `_env_file` to `Settings`.
   - Code never reads `os.environ`, and never `LANGFUSE_*` (or `LANGSMITH_*`) variables. The
     Langfuse keys use the `THREADHAVEN_` names, and the composition root passes them in.
   - Secrets never reach prompts, logs, events or traces (`mask_keys`, `redact_keys`).

## Alternatives considered

### Keep the Keychain as the preferred option, `.env` as a fallback (P0-11 and P1-04)

Rejected for now by the owner: two ways to set each key, and the preferred one needs a separate
command per key.

### Keep `keyring` installed but unused

Rejected: dead code and a dependency with no caller. Git history keeps it for when it comes back.

## Consequences

- One place to configure the app. `.env.example` lists every key a fresh checkout needs.
- Keys sit in plain text in `.env` on disk. It is git-ignored and must stay out of shared and
  synced folders (`.env.example` says so).
- The vault of plan section 9 (an encrypted file, or the OS keychain on the desktop app) is still
  the long-term design. Bringing it back is a new ADR and a card; this one does not change the
  plan's later milestones.
- Locked tests in `apps/api/tests/locked/` that exercised the Keychain (`test_wiring.py`,
  `test_tracing.py`, `test_tracing_app.py`) are replaced by the Architect in a commit of their own;
  card P1-05 maps every old assertion to its counterpart or says why it has none.
