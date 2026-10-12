---
description: Review the current changes for correctness, security and missing tests
agent: code-reviewer
subtask: true
---

Target: $ARGUMENTS (default: `git diff main` plus untracked files).

Read AGENTS.md and, if a task card is named, `docs/cards/<ID>.md` first.
Run `just check` when it exists. Report findings as:

[SEVERITY] Short title
File: path:line
Issue: what is wrong and why it matters
Fix: the concrete change

Do not edit files unless this command's agent is allowed to and the card asks for it.
