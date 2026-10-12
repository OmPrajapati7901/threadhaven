#!/usr/bin/env bash
# Fails unless docs/cards/LOG.md gains a row for the card this branch works on (AGENTS.md, "Card log").
# Usage: scripts/check_card_log.sh [base-ref]   Default base is main, else origin/main (fresh
# clones have only the remote branch). CI sets CARD_BRANCH because pull-request checkouts are detached.
set -euo pipefail

branch="${CARD_BRANCH:-$(git rev-parse --abbrev-ref HEAD)}"

if [[ ! "$branch" =~ ^card/([A-Z][A-Z0-9]*-[0-9]+) ]]; then
  echo "card log: $branch is not a card branch, nothing to check"
  exit 0
fi
card_id="${BASH_REMATCH[1]}"

base="${1:-}"
if [[ -z "$base" ]]; then
  for candidate in main origin/main; do
    if git rev-parse --verify --quiet "$candidate" >/dev/null; then
      base="$candidate"
      break
    fi
  done
fi
if [[ -z "$base" ]] || ! git rev-parse --verify --quiet "$base" >/dev/null; then
  echo "card log: cannot find the base branch (main or origin/main) to compare against" >&2
  exit 1
fi

# Rows already committed on this branch, plus uncommitted edits in the working tree.
if git diff --unified=0 "$base"...HEAD -- docs/cards/LOG.md | grep -qE "^\+\|[^|]+\| ${card_id} \|" ||
  git diff --unified=0 HEAD -- docs/cards/LOG.md | grep -qE "^\+\|[^|]+\| ${card_id} \|"; then
  echo "card log: docs/cards/LOG.md has a row for ${card_id}"
else
  echo "card log: add your row for ${card_id} to docs/cards/LOG.md (AGENTS.md, \"Card log\")" >&2
  exit 1
fi
