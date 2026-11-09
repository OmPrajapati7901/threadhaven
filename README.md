# Threadhaven

A single-user, local-first agent workspace. Python (FastAPI) owns all agent behaviour; the
TypeScript web app only renders state and sends input.

- Plan: [docs/plan.md](docs/plan.md)
- Build process: [docs/playbook.md](docs/playbook.md)
- Task cards and the work log: [docs/cards/](docs/cards/README.md)
- Rules for coding agents: [AGENTS.md](AGENTS.md)

## Prerequisites

| Tool | Version | Install on macOS |
| --- | --- | --- |
| uv | 0.11 or newer | `brew install uv` |
| Python | 3.14, from `.python-version` | uv downloads it on first `uv sync` |
| Node | 26, from `.node-version` | `brew install node` |
| pnpm | 11.25, from `packageManager` in `package.json` | `brew install pnpm` |
| just | 1.x | `brew install just` |

## Getting started

```sh
uv sync          # Python workspace into .venv
pnpm install     # TypeScript workspace
just dev         # API on http://localhost:8000, web app on http://localhost:5173
```

The web app proxies `/api` to the API, so `http://localhost:5173/api/v1/health` works too.

## Everyday commands

| Command | What it does |
| --- | --- |
| `just check` | Everything CI runs: lint, format check, types, import layers, size limits, tests, card log |
| `just test <package>` | One package's tests: `contracts`, `core`, `db`, `providers`, `tools`, `evals`, `api` or `web` |
| `just fmt` | Format Python (ruff) and TypeScript (Biome) in place |
| `just gen` | Regenerate the OpenAPI file and the TypeScript client (from card P0-04) |

## Configuration

Settings come from `THREADHAVEN_*` environment variables (`packages/py/core/src/threadhaven_core/settings.py`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `THREADHAVEN_DATA_DIR` | `.data` | Database, files, logs and vault (git-ignored); `just dev` always uses the repo root's `.data` |
| `THREADHAVEN_LOG_LEVEL` | `INFO` | Log level |

For local development the API also reads a git-ignored `.env` in the directory it starts in (copy
`.env.example`); real environment variables win over it. Every key lives in `.env` for now (ADR-0006, no
Keychain): `THREADHAVEN_MODEL_API_KEY` for the model provider (unset means a local endpoint) and
`THREADHAVEN_LANGFUSE_PUBLIC_KEY` / `THREADHAVEN_LANGFUSE_SECRET_KEY` for tracing.

### Local Langfuse

Traces can stay on this Mac in a self-hosted Langfuse defined in `infra/langfuse/` (seven
containers, about 3–5 GB of RAM while running, so start it only when you want traces):

1. Start Docker Desktop, then `just langfuse-up` (the first start takes a few minutes).
2. Copy the "Local Langfuse" lines from `.env.example` into `.env`, then `just dev`.
3. Open http://localhost:3000 and log in as `owner@threadhaven.local` / `threadhaven-local-1`; the
   `threadhaven` project holds the traces, one session per conversation.
4. `just langfuse-down` stops it and keeps the traces. To delete them too:
   `docker compose -f infra/langfuse/docker-compose.yml down -v`.

The passwords and keys in that stack are fixed, public, local-only values; it listens on
`127.0.0.1` only (web on 3000, MinIO on 9190).

## Layout

```text
apps/api            FastAPI app (Python)
apps/web            React + Vite web app (TypeScript)
packages/py/*       contracts, core, db, providers, tools, evals
packages/ts/*       api-client and ui (from cards P0-04 and P0-19)
scripts/            developer scripts used by just and CI
docs/               plan, playbook, task cards, spikes, ADRs
```

## Working on a card

1. Read `AGENTS.md` and `docs/cards/<ID>.md`.
2. Branch `card/<ID>-<slug>` and add your row to `docs/cards/LOG.md`.
3. Make `just check` green, update the log row, and open a PR from the template.
