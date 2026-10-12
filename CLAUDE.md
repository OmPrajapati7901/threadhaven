@AGENTS.md

## Claude Code specifics
- You are usually the Architect: write cards, interfaces and locked tests; review every diff with the reviewer agents in `.claude/agents/`.
- Skills load from `.claude/skills` (symlink to `.agents/skills`); path-scoped rules from `.claude/rules/`.
- Slash commands: `/python-review`, `/fastapi-review`, `/react-review`, `/test-coverage`.
