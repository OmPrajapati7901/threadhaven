# Threadhaven task runner. Recipe names are referenced by every task card.

python_packages := "contracts core db providers tools evals"

# List the available recipes.
default:
    @just --list

# Run the API (uvicorn on :8000) and the web app (Vite on :5173, proxying /api).
dev:
    pnpm turbo run dev

# Lint, format check, typecheck, import layers, size limits, tests, and the card log row.
check:
    uv run ruff check .
    uv run ruff format --check .
    uv run pyright
    uv run lint-imports
    uv run python scripts/check_sizes.py
    uv run python scripts/check_ts_deps.py
    uv run python scripts/sync_agents.py --check
    uv run pytest
    pnpm biome ci .
    pnpm turbo run typecheck test
    scripts/check_card_log.sh

# Run one package's tests: contracts, core, db, providers, tools, evals, api or web.
test pkg:
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ "{{ pkg }}" == "api" ]]; then
      uv run pytest apps/api/tests
    elif [[ " {{ python_packages }} " == *" {{ pkg }} "* ]]; then
      uv run pytest "packages/py/{{ pkg }}/tests"
    else
      pnpm --filter "{{ pkg }}" --fail-if-no-match test
    fi

# Format Python and TypeScript sources in place.
fmt:
    uv run ruff format .
    pnpm biome format --write .

# Regenerate .claude/agents, .opencode/agents and .codex/agents from .agents/agents.
sync-agents:
    uv run python scripts/sync_agents.py

# Regenerate schemas/openapi.json and the TypeScript client.
gen:
    @echo "added by P0-04"
