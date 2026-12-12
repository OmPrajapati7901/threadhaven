# Threadhaven task runner. Recipe names are referenced by every task card.

python_packages := "contracts core db providers tools evals"

# List the available recipes.
default:
    @just --list

# Run the API (uvicorn on :8000) and the web app (Vite on :5173, proxying /api).
# A git-ignored .env at the repo root is exported for this recipe only (see .env.example).
dev: migrate
    #!/usr/bin/env bash
    set -euo pipefail
    if [[ -f .env ]]; then set -a; source ./.env; set +a; fi
    # turbo starts the API from apps/api, so a relative data dir would miss the database that
    # `migrate` just made at ./.data (alembic's env.py always uses ./.data): pin it absolutely.
    case "${THREADHAVEN_DATA_DIR:-.data}" in
      .data | ./.data | "$PWD/.data") export THREADHAVEN_DATA_DIR="$PWD/.data" ;;
      *) echo "just dev migrates ./.data only; unset THREADHAVEN_DATA_DIR (now '$THREADHAVEN_DATA_DIR')" >&2; exit 1 ;;
    esac
    pnpm turbo run dev

# Create or upgrade the local database at .data/threadhaven.db.
migrate:
    uv run alembic -c packages/py/db/alembic.ini upgrade head

# Start the local telemetry viewer on demand.
obs:
    docker run --rm -d --name th-aspire -p 18888:18888 -p 4317:18889 -p 4318:18890 mcr.microsoft.com/dotnet/aspire-dashboard:13.6.1
    @echo "UI: http://localhost:18888  then run: THREADHAVEN_OTLP_ENDPOINT=http://localhost:4318 just dev"

# Start the local Langfuse stack (infra/langfuse) and wait until it answers; traces are kept.
langfuse-up:
    #!/usr/bin/env bash
    set -euo pipefail
    docker compose -f infra/langfuse/docker-compose.yml up -d
    echo "waiting for Langfuse (the first start takes a few minutes)..."
    for _ in $(seq 1 120); do
      if curl -fsS -o /dev/null http://localhost:3000/api/public/health; then
        echo "Langfuse is up: http://localhost:3000  (owner@threadhaven.local / threadhaven-local-1)"
        exit 0
      fi
      sleep 3
    done
    echo "Langfuse did not answer within 6 minutes; see: docker compose -f infra/langfuse/docker-compose.yml logs langfuse-web" >&2
    exit 1

# Stop the local Langfuse stack; its data stays in Docker volumes.
langfuse-down:
    docker compose -f infra/langfuse/docker-compose.yml down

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
    just check-drift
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

# Browser tests: a fresh migrated data dir, the API with the scripted fake model, Vite, Chromium.
e2e:
    #!/usr/bin/env bash
    set -euo pipefail
    data_dir="$(mktemp -d)"
    trap 'rm -rf "$data_dir"' EXIT
    export THREADHAVEN_DATA_DIR="$data_dir/.data"
    export THREADHAVEN_MODEL_PROVIDER=fake
    export THREADHAVEN_FAKE_SCRIPT="$PWD/apps/web/e2e/fixtures/chat_script.json"
    export THREADHAVEN_FAKE_DELAY_S=0.25
    export THREADHAVEN_KB_DIR="$PWD/packages/py/tools/tests/fixtures/sample_kb"
    # alembic's env.py always migrates ./.data, so run it from inside the temp dir.
    repo="$PWD"
    (cd "$data_dir" && uv run --project "$repo" alembic -c "$repo/packages/py/db/alembic.ini" upgrade head)
    pnpm --filter @threadhaven/web exec playwright install chromium
    pnpm --filter @threadhaven/web e2e

# Kill -9 recovery: the locked harness test, then one report per seed 0-4 (exits 1 on a failure).
recovery:
    #!/usr/bin/env bash
    set -euo pipefail
    export THREADHAVEN_RUN_RECOVERY=1
    uv run pytest packages/py/evals/tests/locked/test_recovery.py
    for seed in 0 1 2 3 4; do
      uv run python -m threadhaven_evals.recovery.cli --seed "$seed"
    done

# Format Python and TypeScript sources in place.
fmt:
    uv run ruff format .
    pnpm biome format --write .

# Regenerate .claude/agents, .opencode/agents and .codex/agents from .agents/agents.
sync-agents:
    uv run python scripts/sync_agents.py

# Regenerate schemas/openapi.json and the TypeScript client.
# Biome formats the export (biome ci checks it); the generator formats the client via postProcess.
gen:
    uv run python -m threadhaven_api.openapi > schemas/openapi.json
    pnpm biome format --write schemas/openapi.json
    pnpm --filter @threadhaven/api-client gen

# Fail when schemas/openapi.json or the generated client differs from a fresh `just gen`.
check-drift:
    just gen
    git diff --exit-code -- schemas packages/ts/api-client/src/gen
    test -z "$(git status --porcelain -- schemas packages/ts/api-client/src/gen)"
