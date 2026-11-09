# Architecture Decision Records

One file per decision, numbered in order. Layout: Title, Status, Date, Context, Decision,
Alternatives considered, Consequences (`.agents/skills/architecture-decision-records/SKILL.md`).
A superseded ADR stays in place and links to its replacement.

| ADR | Title | Status | Date |
| --- | --- | --- | --- |
| [0001](0001-focused-build-on-libraries.md) | Build a focused app on libraries | Accepted | 2026-10-12 |
| [0002](0002-ideas-only-from-agpl-and-open-webui.md) | Ideas only, never code, from AGPL projects and Open WebUI | Accepted | 2026-10-12 |
| [0003](0003-python-version-and-uuid7.md) | Python 3.14 with stdlib `uuid.uuid7()` | Accepted | 2026-10-12 |
| [0004](0004-durable-execution.md) | Own durable run journal; no DBOS Transact or LangGraph | Superseded in part by 0005 | 2026-10-18 |
| [0005](0005-adopt-langgraph-and-langchain.md) | Run the agent loop on LangGraph and LangChain chat models, traced to Langfuse | Accepted; Keychain keys superseded by 0006 | 2026-11-07 |
| [0006](0006-secrets-from-env-file.md) | Secrets come from the `.env` file for now, not the macOS Keychain | Accepted | 2026-11-09 |
